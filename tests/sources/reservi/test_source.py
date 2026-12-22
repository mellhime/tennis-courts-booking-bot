import threading
from datetime import date, datetime, timedelta

import pytest

from tennis_booking.models import Club, Court, MonthCheck, Service, Slot, Week
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet
from tennis_booking.sources.reservi.source import (
    API_WORKERS,
    COURTS_TTL,
    WEEKS_TTL,
    ReserviSource,
    last_bookable_day,
)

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

    def __init__(
        self,
        free: list[tuple[Club, str, datetime]] = (),
        shift_days: int = 0,
        court_titles: dict[str, list[str]] = COURT_TITLES,
    ) -> None:
        self.free = free
        self.court_titles = court_titles  # клуб → названия его кортов
        self.shift_days = shift_days  # сдвиг окна недели, чтобы изобразить сбой API
        self.requested_weeks: list[int] = []
        self.club_requests = 0

    def clubs(self) -> list[Club]:
        self.club_requests += 1
        return [CLAY, HARD]

    def services(self, club: Club) -> list[Service]:
        return TARIFFS[club.id]

    def courts(self, club: Club, service: Service) -> list[Court]:
        return [
            Court(club=club, id=f'{club.id}-{title}', title=title, service=service)
            for title in self.court_titles[club.id]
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


def service_for(api: FakeApi) -> ReserviSource:
    return ReserviSource(api, now=lambda: NOW)


def describe(slots: list[Slot]) -> list[tuple[str, str, str, int]]:
    return [(f'{s.starts_at:%d.%m %H:%M}', s.court.club.title, s.court.title, s.price) for s in slots]


def test_courts_use_cheapest_tariff_in_every_club():  # у харда первым идёт дорогой тариф
    courts = service_for(FakeApi()).courts()

    assert {court.club.title: court.service.title for court in courts} == {
        'КРЫТЫЕ КОРТЫ ГРУНТ': 'Крытый корт Грунт до 3 человек',
        'КРЫТЫЕ КОРТЫ ХАРД': 'Крытый корт Хард до 4 человек',
    }


def test_courts_are_requested_again_only_after_ttl():
    api = FakeApi()
    clock = [NOW]
    service = ReserviSource(api, now=lambda: clock[0])

    service.courts()
    clock[0] = NOW + COURTS_TTL - timedelta(minutes=1)
    service.courts()
    assert api.club_requests == 1

    clock[0] = NOW + COURTS_TTL
    service.courts()
    assert api.club_requests == 2


def test_weeks_requests_api_workers_courts_at_once():
    class ManyCourtsApi(FakeApi):
        def __init__(self) -> None:
            titles = [f'Корт №{n}' for n in range(2 * API_WORKERS)]
            super().__init__(
                free=[(CLAY, title, datetime(2026, 12, 8, 7 + n)) for n, title in enumerate(titles)],
                court_titles={CLAY.id: titles, HARD.id: []},
            )
            self.all_in = threading.Barrier(API_WORKERS, timeout=5)  # последовательные запросы его не дождутся
            self.lock = threading.Lock()
            self.active = self.max_active = 0

        def free_slots(self, court: Court, week: int) -> Week:
            with self.lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            self.all_in.wait()
            with self.lock:
                self.active -= 1
            return super().free_slots(court, week)

    api = ManyCourtsApi()
    service = service_for(api)

    weeks = service.weeks(0)

    assert api.max_active == API_WORKERS
    assert [week.slots[0].court for week in weeks] == service.courts()  # порядок кортов сохранён


def test_week_is_requested_again_only_after_ttl():
    api = FakeApi()
    clock = [NOW]
    service = ReserviSource(api, now=lambda: clock[0])

    service.slots_on(date(2026, 12, 8))
    clock[0] = NOW + WEEKS_TTL - timedelta(seconds=1)
    service.slots_on(date(2026, 12, 10))  # другой день той же недели
    assert api.requested_weeks == [0, 0, 0]  # по запросу на корт

    clock[0] = NOW + WEEKS_TTL
    service.slots_on(date(2026, 12, 10))
    assert api.requested_weeks == [0, 0, 0] * 2


def test_week_cache_does_not_outlive_the_day():
    api = FakeApi()
    clock = [datetime(2026, 12, 7, 23, 58)]
    service = ReserviSource(api, now=lambda: clock[0])

    service.weeks(0)
    clock[0] = datetime(2026, 12, 8, 0, 1)  # меньше WEEKS_TTL, но неделя 0 — уже с 08.12
    service.weeks(0)

    assert api.requested_weeks == [0, 0, 0] * 2


def test_failed_week_is_not_cached():
    class FailingOnceApi(FakeApi):
        def free_slots(self, court: Court, week: int) -> Week:
            if not self.requested_weeks:
                self.requested_weeks.append(week)
                raise ApiError('1C: Сервер временно не доступен')
            return super().free_slots(court, week)

    api = FailingOnceApi()
    service = service_for(api)

    with pytest.raises(ApiError):
        service.weeks(0)
    service.weeks(0)

    assert len(api.requested_weeks) > 1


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


def test_slots_on_orders_courts_by_number():
    at = datetime(2026, 12, 12, 7, 0)
    api = FakeApi(
        free=[(HARD, 'Корт №10', at), (HARD, 'Корт №3', at)],
        court_titles={CLAY.id: [], HARD.id: ['Корт №10', 'Корт №3']},
    )

    assert [slot.court.title for slot in service_for(api).slots_on(at.date())] == ['Корт №3', 'Корт №10']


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
    with pytest.raises(DayPassed, match='уже прошло'):
        service_for(FakeApi()).slots_on(date(2026, 12, 6))


def test_slots_on_after_next_month_is_not_open_without_requests():
    api = FakeApi()

    with pytest.raises(NotOpenYet) as closed:
        service_for(api).slots_on(date(2027, 2, 1))

    assert closed.value.last_day == date(2027, 1, 31)
    assert api.club_requests == 0 and api.requested_weeks == []


@pytest.mark.parametrize(
    ('today', 'last'),
    [
        (date(2026, 12, 1), date(2027, 1, 31)),
        (date(2026, 12, 31), date(2027, 1, 31)),
        (date(2027, 1, 31), date(2027, 2, 28)),
        (date(2028, 1, 15), date(2028, 2, 29)),
        (date(2027, 7, 1), date(2027, 8, 31)),
        (date(2027, 11, 30), date(2027, 12, 31)),
    ],
)
def test_last_bookable_day(today, last):
    assert last_bookable_day(today) == last


def test_slots_on_raises_when_api_returns_another_week():
    with pytest.raises(ApiError, match='вместо недели'):
        service_for(FakeApi(shift_days=2)).slots_on(date(2026, 12, 8))


def test_check_month_closed_ignores_free_slots_of_the_previous_month():
    # Неделя 3 (28.12–04.01) захватывает конец декабря: свободный слот 29.12 не открывает январь.
    api = FakeApi(free=[(HARD, 'Корт №1', datetime(2026, 12, 29, 7, 0))])

    result = service_for(api).check_month(date(2027, 1, 1))

    assert result == MonthCheck(month=date(2027, 1, 1), first_slot=None)
    assert sorted(set(api.requested_weeks)) == [3, 4, 5, 6, 7]  # 28.12 … 01.02 — весь январь


def test_check_month_open_stops_at_the_first_slot():
    slot_time = datetime(2027, 1, 20, 9, 0)
    api = FakeApi(free=[(CLAY, 'Корт №2', slot_time)])

    result = service_for(api).check_month(date(2027, 1, 15))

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
