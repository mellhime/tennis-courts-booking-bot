from datetime import date, datetime

import pytest

from tennis_booking.bot_messages import (
    TELEGRAM_LIMIT,
    USERS_PER_PAGE,
    VenueDay,
    WatchAttempt,
    format_day,
    format_month_open,
    format_status,
    format_users,
    parse_courts,
    split_message,
)
from tennis_booking.models import Club, MonthCheck, Venue
from tennis_booking.storage import User, UserStatus
from tests.bot.helpers import DAY, HARD, JANUARY, STADIUM, slot

TODAY = date(2026, 12, 7)
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')


@pytest.mark.parametrize(
    ('args', 'venue', 'day'),
    [
        (['2026-12-12'], None, DAY),
        (['«2026-12-12»'], None, DAY),
        (['"2026-12-12",'], None, DAY),
        (['spartak', '2026-12-12'], Venue.SPARTAK, DAY),
        (['Lunda', '2026-12-12'], Venue.LUNDA, DAY),
        (['lunda,', '2026-12-12'], Venue.LUNDA, DAY),
        (['2027-03-01'], None, date(2027, 3, 1)),  # открыта ли запись, решает клуб
        ([], None, None),  # без даты — календарь
        (['Lunda'], Venue.LUNDA, None),
    ],
)
def test_parse_courts(args, venue, day):
    assert parse_courts(args, today=TODAY) == (venue, day)


@pytest.mark.parametrize(
    ('args', 'error'),
    [
        (['lunda', '2026-12-12', 'вечер'], 'Формат: /courts'),
        (['2026-12-12', 'lunda'], 'Формат: /courts'),
        (['12.12'], 'Не понял дату «12.12»'),
        (['luna', '2026-12-12'], 'Не знаю клуб «luna». Клубы: spartak, lunda.'),
        (['2026-12-06'], '06.12.2026 уже прошло'),
    ],
)
def test_parse_courts_rejects_bad_input(args, error):
    with pytest.raises(ValueError, match=error):
        parse_courts(args, today=TODAY)


def test_format_day_has_a_section_per_venue_with_slots_by_club():
    spartak = [slot(CLAY, 'Корт №2', 7, 3600), slot(HARD, 'Корт №1', 7), slot(CLAY, 'Корт №1', 22, 2900)]
    lunda = [slot(STADIUM, 'Крытые парные корты', 8, 2500)]

    assert format_day(DAY, [VenueDay(Venue.SPARTAK, spartak), VenueDay(Venue.LUNDA, lunda)]) == (
        '12.12 (сб)\n'
        '\n'
        'Спартак, свободных слотов: 3\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ГРУНТ · до N человек\n'
        '07:00  Корт №2 — 3600₽\n'
        '22:00  Корт №1 — 2900₽\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ХАРД · до N человек\n'
        '07:00  Корт №1 — 3400₽\n'
        '\n'
        'Lunda, свободных слотов: 1\n'
        '\n'
        'Стадион «Связист» · до N человек\n'
        '08:00  Крытые парные корты — 2500₽'
    )


@pytest.mark.parametrize(
    ('venue', 'section'),
    [
        (Venue.SPARTAK, 'Спартак: свободных кортов нет — всё занято или запись ещё не открыта.'),
        (Venue.LUNDA, 'Lunda: свободных кортов нет — всё занято.'),  # день за maxDate — closed_after
    ],
)
def test_format_day_without_slots_names_only_possible_reasons(venue, section):
    assert format_day(DAY, [VenueDay(venue, [])]) == f'12.12 (сб)\n\n{section}'


def test_format_day_says_after_which_day_booking_is_not_open():
    venues = [
        VenueDay(Venue.SPARTAK, [slot(HARD, 'Корт №1', 7)]),
        VenueDay(Venue.LUNDA, [], closed_after=date(2026, 12, 31)),
    ]

    assert format_day(DAY, venues).endswith('\n\nLunda: запись пока не открыта дальше 31.12.2026.')


def test_format_day_shows_the_venue_that_failed_next_to_the_other():
    venues = [VenueDay(Venue.SPARTAK, []), VenueDay(Venue.LUNDA, [], error='Lunda ответила HTTP 400')]

    assert format_day(DAY, venues) == (
        '12.12 (сб)\n'
        '\n'
        'Спартак: свободных кортов нет — всё занято или запись ещё не открыта.\n'
        '\n'
        'Lunda: не удалось получить расписание (Lunda ответила HTTP 400), попробуй позже.'
    )


def test_format_month_open():
    first_slot = slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3))

    assert format_month_open(MonthCheck(month=JANUARY, first_slot=first_slot)) == (
        'Открылась запись на 01.2027.\n'
        'Первый найденный свободный слот: 03.01 (вс) 10:00, КРЫТЫЕ КОРТЫ ХАРД, Корт №1 — 3400₽ (до N человек)\n'
        'Все слоты на этот день: /courts spartak 2027-01-03'
    )


def test_split_message_keeps_lines_and_limit():
    text = '\n'.join(f'{n:03} — строка с кириллицей' for n in range(500))

    chunks = split_message(text)

    assert len(chunks) > 1
    assert all(len(chunk.encode('utf-16-le')) <= 2 * TELEGRAM_LIMIT for chunk in chunks)
    assert '\n'.join(chunks) == text


@pytest.mark.parametrize(
    ('month', 'notified_at', 'undelivered', 'last', 'text'),
    [
        (JANUARY, datetime(2026, 12, 21, 14, 5), False, None, 'Запись на 01.2027 открыта — заметил 21.12 14:05.'),
        (
            JANUARY,
            datetime(2026, 12, 21, 14, 5),
            True,
            None,
            'Запись на 01.2027 открыта — заметил 21.12 14:05.\nУведомление тебе не ушло, повторю через час.',
        ),
        (
            JANUARY,
            None,
            False,
            None,
            'Слежу за записью на 01.2027, проверяю раз в час.\nПроверка идёт, результата ещё нет.',
        ),
        (
            JANUARY,
            None,
            False,
            WatchAttempt(at=datetime(2026, 12, 20, 10, 3), month=JANUARY, error=None),
            'Слежу за записью на 01.2027, проверяю раз в час.\nПоследняя проверка 20.12 10:03: свободных слотов нет.',
        ),
        (
            JANUARY,
            None,
            False,
            WatchAttempt(at=datetime(2026, 12, 20, 10, 3), month=JANUARY, error='1C: Сервер временно не доступен'),
            'Слежу за записью на 01.2027, проверяю раз в час.\n'
            'Последняя проверка 20.12 10:03 не удалась: 1C: Сервер временно не доступен',
        ),
        (  # проверка прошлого месяца к текущему не относится
            date(2027, 2, 1),
            None,
            False,
            WatchAttempt(at=datetime(2026, 12, 31, 23, 3), month=JANUARY, error=None),
            'Слежу за записью на 02.2027, проверяю раз в час.\nПроверка идёт, результата ещё нет.',
        ),
    ],
)
def test_format_status(month, notified_at, undelivered, last, text):
    assert format_status(month, notified_at, undelivered, last) == text


def test_format_users():
    users = [
        User(chat_id=1, name='Аня (@anya)', status=UserStatus.ACTIVE, joined_at=datetime(2026, 12, 11, 18, 30)),
        User(chat_id=2, name='Боря', status=UserStatus.BLOCKED, joined_at=datetime(2026, 12, 12, 9, 0)),
        User(chat_id=3, name='Вика', status=UserStatus.LEFT, joined_at=datetime(2026, 12, 12, 10, 0)),
    ]

    assert format_users(users, 0) == (
        'Пользователей: 3, активных: 1.\n'
        '1. Аня (@anya) — активен, с 11.12.2026\n'
        '2. Боря — заблокирован, с 12.12.2026\n'
        '3. Вика — выбыл (заблокировал бота), с 12.12.2026'
    )


def test_format_users_without_users():
    assert format_users([], 0) == 'Пользователей пока нет.'


def test_format_users_pages_number_users_through_the_list():
    users = [
        User(chat_id=n, name=f'Игрок {n}', status=UserStatus.ACTIVE, joined_at=datetime(2026, 12, 11))
        for n in range(1, 2 * USERS_PER_PAGE + 2)
    ]

    pages = [format_users(users, page).splitlines() for page in range(3)]

    assert [page[0] for page in pages] == [f'Пользователей: 31, активных: 31. Страница {n} из 3.' for n in (1, 2, 3)]
    assert pages[1][1] == '16. Игрок 16 — активен, с 11.12.2026'
    assert pages[2][1:] == ['31. Игрок 31 — активен, с 11.12.2026']


def test_format_users_page_with_the_longest_names_fits_in_a_message():
    part = '🎾' * 25 + 'Я' * 39  # имя и фамилия в Telegram — до 64 символов, username — до 32
    name = f'{part} {part} (@{"a" * 32})'
    users = [
        User(chat_id=n, name=name, status=UserStatus.LEFT, joined_at=datetime(2026, 12, 11))
        for n in range(10_000, 10_000 + 2 * USERS_PER_PAGE)
    ]

    assert len(format_users(users, 1).encode('utf-16-le')) <= 2 * TELEGRAM_LIMIT
