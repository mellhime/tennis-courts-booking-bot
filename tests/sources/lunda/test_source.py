from datetime import date, datetime

import pytest

from tennis_booking.models import Court, Service, Slot
from tennis_booking.sources import DayPassed, NotOpenYet
from tennis_booking.sources.lunda.api import CLUB
from tennis_booking.sources.lunda.source import LundaSource

DAY = date(2026, 12, 18)
SINGLES = Court(club=CLUB, id='auto-0000002', title='Крытые одиночные корты', service=Service('s', 'Менее 4', 2500))
DOUBLES = Court(club=CLUB, id='auto-0000001', title='Крытые парные корты', service=Service('d', 'Менее 4', 2500))


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute)


class FakeApi:
    """Свободное время дня и категории на каждое время; `asked` — на какое время запрашивались цены."""

    def __init__(self, offers: dict[datetime, list[Court]], max_date: date = date(2026, 12, 31)) -> None:
        self.offers_at = offers
        self.last_day = max_date
        self.days: list[date] = []
        self.asked: list[datetime] = []

    def max_date(self) -> date:
        return self.last_day

    def slot_times(self, day: date) -> list[datetime]:
        self.days.append(day)
        return list(self.offers_at)

    def offers(self, starts_at: datetime) -> list[Slot]:
        self.asked.append(starts_at)
        return [
            Slot(court=court, starts_at=starts_at, length_min=60, price=2500) for court in self.offers_at[starts_at]
        ]


def test_slots_of_each_free_category_by_time_and_category():
    api = FakeApi({at(23): [SINGLES, DOUBLES], at(8): [DOUBLES, SINGLES]})

    slots = LundaSource(api, now=lambda: datetime(2026, 12, 17, 12)).slots_on(DAY)

    assert [(slot.starts_at, slot.court) for slot in slots] == [
        (at(8), SINGLES),
        (at(8), DOUBLES),
        (at(23), SINGLES),
        (at(23), DOUBLES),
    ]
    assert api.days == [DAY]


def test_started_slots_are_skipped_without_asking_their_price():
    api = FakeApi({at(8): [SINGLES], at(10): [SINGLES], at(10, 30): [SINGLES], at(23): [SINGLES]})

    slots = LundaSource(api, now=lambda: at(10, 15)).slots_on(DAY)

    assert [slot.starts_at for slot in slots] == [at(10, 30), at(23)]
    assert api.asked == [at(10, 30), at(23)]


def test_past_day_is_rejected_without_requests():
    api = FakeApi({})

    with pytest.raises(DayPassed, match='17.12.2026 уже прошло'):
        LundaSource(api, now=lambda: at(9)).slots_on(date(2026, 12, 17))
    assert api.days == []


def test_day_after_max_date_is_not_open_without_asking_slots():
    api = FakeApi({}, max_date=date(2026, 12, 31))

    with pytest.raises(NotOpenYet) as closed:
        LundaSource(api, now=lambda: at(9)).slots_on(date(2027, 1, 1))

    assert closed.value.last_day == date(2026, 12, 31)
    assert api.days == []
