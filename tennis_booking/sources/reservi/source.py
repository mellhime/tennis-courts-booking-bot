"""Источник ТЦ «Спартак»: свободные корты на дату и проверка, открыта ли запись на месяц."""

import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from tennis_booking.dates import moscow_now, next_month
from tennis_booking.models import Court, MonthCheck, Service, Slot, Week
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet
from tennis_booking.sources.reservi.api import CalendarApi

API_WORKERS = 4  # одновременных запросов недель: спайк 11.12 — 15 кортов за 8–10 с вместо 28–42, с 8 не быстрее
COURTS_TTL = timedelta(days=1)  # клубы, тарифы и корты почти не меняются, а это 5 последовательных запросов
# Повторный /courts на любой день той же недели — без 15 запросов. Цена: слот, занятый за это время, ещё виден
WEEKS_TTL = timedelta(minutes=5)


def last_bookable_day(today: date) -> date:
    """Последний день следующего месяца: запись открывают на месяц вперёд."""
    return next_month(next_month(today)) - timedelta(days=1)


def cheapest_tariff(services: list[Service]) -> Service:
    """Тариф клуба с самой низкой базовой ценой: по нему показываем слоты и цены, его название — рядом с клубом."""
    return min(services, key=lambda service: service.price)


class ReserviSource:
    """`Source` ТЦ «Спартак»; `check_month` — только у него: последнего дня записи API не сообщает, и открыт ли месяц,
    видно лишь по свободным слотам. У Lunda для этого есть `maxDate`."""

    def __init__(self, api: CalendarApi, now: Callable[[], datetime] = moscow_now) -> None:
        self.api = api
        self.now = now
        self._courts: tuple[datetime, list[Court]] | None = None  # когда получены и сами корты
        self._weeks: dict[tuple[date, int], tuple[datetime, list[Week]]] = {}  # (день, неделя) → когда и недели

    def courts(self) -> list[Court]:
        """Корты всех клубов по самому дешёвому тарифу клуба; список запрашивается не чаще раза в COURTS_TTL.

        Без блокировки: бот вызывает источник по одной проверке за раз (ApiQueue).
        """
        now = self.now()
        if self._courts is None or now - self._courts[0] >= COURTS_TTL:
            courts: list[Court] = []
            for club in self.api.clubs():
                courts += self.api.courts(club, cheapest_tariff(self.api.services(club)))
            self._courts = now, courts
        return self._courts[1]

    def weeks(self, week: int) -> list[Week]:
        """Неделя `week` каждого корта, по API_WORKERS запросов одновременно; порядок — как у `courts()`.

        Ответ живёт WEEKS_TTL. Номер недели считается от сегодня, поэтому в ключе и день: после полуночи неделя 0 —
        уже другие дни. Ошибка не кэшируется.
        """
        now = self.now()
        self._weeks = {key: cached for key, cached in self._weeks.items() if now - cached[0] < WEEKS_TTL}
        key = now.date(), week
        if key not in self._weeks:
            with ThreadPoolExecutor(API_WORKERS) as pool:
                self._weeks[key] = now, list(pool.map(lambda court: self.api.free_slots(court, week), self.courts()))
        return self._weeks[key][1]

    def last_day(self) -> date:
        """Последний день следующего месяца, без запросов к API и без кэшей: годится и вне очереди к API."""
        return last_bookable_day(self.now().date())

    def slots_on(self, day: date) -> list[Slot]:
        """Свободные слоты всех кортов на `day`, ещё не начавшиеся.

        DayPassed — `day` уже прошёл; NotOpenYet — `day` позже следующего месяца.
        """
        now = self.now()
        if day < now.date():
            raise DayPassed(day)
        last_day = self.last_day()
        if day > last_day:  # каждая такая дата — 15 запросов к API впустую
            raise NotOpenYet(last_day)
        week = (day - now.date()).days // 7

        slots: list[Slot] = []
        for result in self.weeks(week):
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
        last_day = next_month(month) - timedelta(days=1)
        if last_day < now.date():
            raise ValueError(f'{first_day:%m.%Y} уже прошёл')

        next_day = max(first_day, now.date())  # первый ещё не проверенный день месяца
        week = (next_day - now.date()).days // 7
        while next_day <= last_day:
            windows = set()
            for result in self.weeks(week):  # неделя всех кортов целиком, даже если слот у первого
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


def _slot_order(slot: Slot) -> tuple[datetime, str, tuple[str | int, ...]]:
    return slot.starts_at, slot.court.club.title, _natural(slot.court.title)


def _natural(text: str) -> tuple[str | int, ...]:
    """Ключ, в котором числа сравниваются как числа: «Корт №3» раньше «Корт №10».

    split с группой чередует текст и числа, так что на одних местах всегда строки, на других — int.
    """
    return tuple(int(part) if part.isdigit() else part for part in re.split(r'(\d+)', text))
