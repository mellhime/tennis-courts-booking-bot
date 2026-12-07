from datetime import date, datetime, timedelta

import pytest

from tennis_booking.api_client import ApiError
from tennis_booking.court_service import CourtService, small_group_tariff
from tennis_booking.models import Club, Court, MonthCheck, Service, Slot, Week

NOW = datetime(2026, 12, 7, 13, 0)  # понедельник
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')
HARD = Club(id='hard', title='КРЫТЫЕ КОРТЫ ХАРД')
TARIFFS = {
    CLAY.id: [
        Service(id='clay-up-to-3', title='Крытый корт Грунт до 3 человек', price=2600),
        Service(id='clay-from-3', title='Крытый корт Грунт от 3 человек', price=3400),
    ],
    HARD.id: [
        Service(id='hard-from-4', title='Крытый корт Хард  от 4 человек', price=3100),
        Service(id='hard-up-to-4', title='Крытый корт Хард до 4 человек', price=2600),
    ],
}
COURT_TITLES = {CLAY.id: ['Корт №1', 'Корт №2'], HARD.id: ['Корт №1']}


class FakeApi:
    """CalendarApi без сети: неделя N — 8 дней с NOW + 7·N, как у настоящего API; свободны слоты из `free`."""

    def __init__(self, free: list[tuple[Club, str, datetime]] = (), shift_days: int = 0) -> None:
        self.free = free
        self.shift_days = shift_days  # сдвиг окна недели, чтобы изобразить сбой API
        self.requested_weeks: list[int] = []

    def clubs(self) -> list[Club]:
        return [CLAY, HARD]

    def services(self, club: Club) -> list[Service]:
        return TARIFFS[club.id]

    def courts(self, club: Club, service: Service) -> list[Court]:
        return [
            Court(club=club, id=f'{club.id}-{title}', title=title, service=service) for title in COURT_TITLES[club.id]
        ]

    def free_slots(self, court: Court, week: int) -> Week:
        self.requested_weeks.append(week)
        first_day = NOW.date() + timedelta(days=7 * week + self.shift_days)
        last_day = first_day + timedelta(days=7)
        slots = tuple(
            Slot(court=court, starts_at=starts_at, length_min=60, price=court.service.price)
            for club, court_title, starts_at in self.free
            if club == court.club and court_title == court.title and first_day <= starts_at.date() <= last_day
        )
        return Week(first_day=first_day, last_day=last_day, slots=slots)


def service_for(api: FakeApi) -> CourtService:
    return CourtService(api, now=lambda: NOW)


def describe(slots: list[Slot]) -> list[tuple[str, str, str, int]]:
    return [(f'{s.starts_at:%d.%m %H:%M}', s.court.club.title, s.court.title, s.price) for s in slots]


def test_courts_use_small_group_tariff_in_every_club():
    courts = service_for(FakeApi()).courts()

    assert {court.club.title: court.service.title for court in courts} == {
        'КРЫТЫЕ КОРТЫ ГРУНТ': 'Крытый корт Грунт до 3 человек',
        'КРЫТЫЕ КОРТЫ ХАРД': 'Крытый корт Хард до 4 человек',
    }


@pytest.mark.parametrize(
    'titles',
    [
        ['Крытый корт Хард от 4 человек'],
        ['Крытый корт Хард до 2 человек', 'Крытый корт Хард до 4 человек'],
    ],
)
def test_small_group_tariff_requires_exactly_one_match(titles):
    services = [Service(id=str(n), title=title, price=1000) for n, title in enumerate(titles)]

    with pytest.raises(ApiError, match='до N человек'):
        small_group_tariff(HARD, services)


def test_slots_on_returns_slots_of_the_day_sorted():
    api = FakeApi(
        free=[
            (CLAY, 'Корт №1', datetime(2026, 12, 12, 22, 0)),
            (HARD, 'Корт №1', datetime(2026, 12, 12, 7, 0)),
            (CLAY, 'Корт №2', datetime(2026, 12, 12, 7, 0)),
            (CLAY, 'Корт №1', datetime(2026, 12, 13, 7, 0)),
        ]
    )

    slots = service_for(api).slots_on(date(2026, 12, 12))

    assert describe(slots) == [
        ('12.12 07:00', 'КРЫТЫЕ КОРТЫ ГРУНТ', 'Корт №2', 2600),
        ('12.12 07:00', 'КРЫТЫЕ КОРТЫ ХАРД', 'Корт №1', 2600),
        ('12.12 22:00', 'КРЫТЫЕ КОРТЫ ГРУНТ', 'Корт №1', 2600),
    ]
    assert set(api.requested_weeks) == {0}


def test_slots_on_today_skips_slots_that_already_started():
    api = FakeApi(
        free=[(CLAY, 'Корт №1', datetime(2026, 12, 7, 10, 0)), (CLAY, 'Корт №1', datetime(2026, 12, 7, 18, 0))]
    )

    assert describe(service_for(api).slots_on(date(2026, 12, 7))) == [
        ('07.12 18:00', 'КРЫТЫЕ КОРТЫ ГРУНТ', 'Корт №1', 2600)
    ]


def test_slots_on_requests_the_week_containing_the_day():
    api = FakeApi()

    service_for(api).slots_on(date(2026, 12, 15))

    assert set(api.requested_weeks) == {1}


def test_slots_on_rejects_past_day():
    with pytest.raises(ValueError, match='уже прошло'):
        service_for(FakeApi()).slots_on(date(2026, 12, 6))


def test_slots_on_raises_when_api_returns_another_week():
    with pytest.raises(ApiError, match='вместо недели'):
        service_for(FakeApi(shift_days=2)).slots_on(date(2026, 12, 8))


def test_check_month_closed_ignores_free_slots_of_the_previous_month():
    # Неделя 3 (28.12–04.01) захватывает конец декабря: свободный слот 29.12 не открывает январь.
    api = FakeApi(free=[(HARD, 'Корт №1', datetime(2026, 12, 29, 7, 0))])

    result = service_for(api).check_month(date(2027, 1, 1))

    assert result == MonthCheck(month=date(2027, 1, 1), first_slot=None)
    assert not result.is_open
    assert sorted(set(api.requested_weeks)) == [3, 4, 5, 6, 7]  # 28.12 … 01.02 — весь январь


def test_check_month_open_stops_at_the_first_slot():
    slot_time = datetime(2027, 1, 20, 9, 0)
    api = FakeApi(free=[(CLAY, 'Корт №2', slot_time)])

    result = service_for(api).check_month(date(2027, 1, 15))

    assert result.is_open
    assert result.month == date(2027, 1, 1)
    assert result.first_slot.starts_at == slot_time
    assert max(api.requested_weeks) == 6  # 18.01–25.01, дальше не идёт


def test_check_month_does_not_hide_api_errors():
    class FailingApi(FakeApi):
        def free_slots(self, court: Court, week: int) -> Week:
            raise ApiError('1C: Сервер временно не доступен')

    with pytest.raises(ApiError, match='не доступен'):
        service_for(FailingApi()).check_month(date(2027, 1, 1))


def test_check_month_raises_when_api_skips_days():
    # Неделя 3 начинается 02.01 вместо 28.12: 1 января никто не проверил.
    with pytest.raises(ApiError, match='пропустил дни 01.01'):
        service_for(FakeApi(shift_days=5)).check_month(date(2027, 1, 1))


def test_check_month_rejects_past_month():
    with pytest.raises(ValueError, match='уже прошёл'):
        service_for(FakeApi()).check_month(date(2026, 11, 1))
