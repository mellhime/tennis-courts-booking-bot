"""Источник стадиона «Связист» (Lunda): свободные корты на дату."""

from collections.abc import Callable
from datetime import date, datetime

from tennis_booking.dates import moscow_now
from tennis_booking.models import Slot
from tennis_booking.sources import DayPassed, NotOpenYet
from tennis_booking.sources.lunda.api import LundaApi


class LundaSource:
    """`Source` стадиона «Связист»: время начала — одним запросом, категории и цены — запросом на каждое время."""

    def __init__(self, api: LundaApi, now: Callable[[], datetime] = moscow_now) -> None:
        self.api = api
        self.now = now

    def last_day(self) -> date:
        """maxDate Lunda — один запрос available-dates."""
        return self.api.max_date()

    def slots_on(self, day: date) -> list[Slot]:
        """Свободные слоты на `day`, ещё не начавшиеся, по времени и категории.

        DayPassed — `day` уже прошёл; NotOpenYet — `day` позже maxDate Lunda.
        """
        now = self.now()
        if day < now.date():
            raise DayPassed(day)
        last_day = self.last_day()
        if day > last_day:  # за maxDate Lunda отдаёт пустой список — как будто всё занято
            raise NotOpenYet(last_day)
        slots: list[Slot] = []
        for starts_at in self.api.slot_times(day):
            if starts_at >= now:  # начавшиеся не показываем и цену на них не запрашиваем
                slots += self.api.offers(starts_at)
        return sorted(slots, key=lambda slot: (slot.starts_at, slot.court.title))
