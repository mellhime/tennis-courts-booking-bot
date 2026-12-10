"""Свободные корты на дату и проверка, открыта ли запись на месяц."""

import calendar
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from tennis_booking.api_client import CalendarApi
from tennis_booking.models import Court, MonthCheck, Service, Slot
from tennis_booking.responses import ApiError

MOSCOW = ZoneInfo('Europe/Moscow')


def moscow_now() -> datetime:
    """Текущее московское время без часового пояса — в том же виде, что время слотов из API."""
    return datetime.now(MOSCOW).replace(tzinfo=None)


def cheapest_tariff(services: list[Service]) -> Service:
    """Тариф клуба с самой низкой базовой ценой: по нему показываем слоты и цены, его название — рядом с клубом."""
    return min(services, key=lambda service: service.price)


class CourtService:
    def __init__(self, api: CalendarApi, now: Callable[[], datetime] = moscow_now) -> None:
        self.api = api
        self.now = now

    def courts(self) -> list[Court]:
        """Корты всех клубов по самому дешёвому тарифу клуба."""
        courts: list[Court] = []
        for club in self.api.clubs():
            courts += self.api.courts(club, cheapest_tariff(self.api.services(club)))
        return courts

    def slots_on(self, day: date) -> list[Slot]:
        """Свободные слоты всех кортов на `day`, ещё не начавшиеся.

        ValueError — `day` уже прошёл, с текстом для пользователя.
        """
        now = self.now()
        if day < now.date():
            raise ValueError(f'{day:%d.%m.%Y} уже прошло')
        week = (day - now.date()).days // 7

        slots: list[Slot] = []
        for court in self.courts():
            result = self.api.free_slots(court, week)
            if not result.first_day <= day <= result.last_day:
                raise ApiError(
                    f'API вернул неделю {result.first_day:%d.%m}–{result.last_day:%d.%m} вместо недели с {day:%d.%m}'
                )
            slots += [slot for slot in result.slots if slot.starts_at.date() == day and slot.starts_at >= now]
        return sorted(slots, key=_slot_order)

    def check_month(self, month: date) -> MonthCheck:
        """Ищет хотя бы один свободный слот в месяце `month` (любое число месяца) и останавливается на первом."""
        now = self.now()
        first_day = month.replace(day=1)
        last_day = month.replace(day=calendar.monthrange(month.year, month.month)[1])
        if last_day < now.date():
            raise ValueError(f'{first_day:%m.%Y} уже прошёл')

        courts = self.courts()
        next_day = max(first_day, now.date())  # первый ещё не проверенный день месяца
        week = (next_day - now.date()).days // 7
        while next_day <= last_day:
            windows = set()
            for court in courts:
                result = self.api.free_slots(court, week)
                windows.add((result.first_day, result.last_day))
                for slot in result.slots:
                    if first_day <= slot.starts_at.date() <= last_day and slot.starts_at >= now:
                        return MonthCheck(month=first_day, first_slot=slot)
            if len(windows) != 1:
                shown = ', '.join(f'{first:%d.%m}–{last:%d.%m}' for first, last in sorted(windows))
                raise ApiError(f'API вернул разные окна дат для недели {week}: {shown}')
            [(window_first, window_last)] = windows
            if window_first > next_day:
                raise ApiError(f'API пропустил дни {next_day:%d.%m}–{window_first:%d.%m}: неделя {week}')
            next_day = window_last + timedelta(days=1)
            week += 1
        return MonthCheck(month=first_day, first_slot=None)


def _slot_order(slot: Slot) -> tuple[datetime, str, str]:
    return slot.starts_at, slot.court.club.title, slot.court.title
