from datetime import date, datetime

import pytest

from tennis_booking.bot_messages import (
    TELEGRAM_LIMIT,
    WatchAttempt,
    format_day,
    format_status,
    format_users,
    last_bookable_day,
    parse_day,
    split_message,
)
from tennis_booking.models import Club, Court, Service, Slot
from tennis_booking.storage import User, UserStatus

TODAY = date(2026, 12, 7)
DAY = date(2026, 12, 12)
JANUARY = date(2027, 1, 1)
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')
HARD = Club(id='hard', title='КРЫТЫЕ КОРТЫ ХАРД')


def slot(club: Club, court_title: str, hour: int, price: int = 3400) -> Slot:
    service = Service(id=f'{club.id}-small', title='до N человек', price=price)
    court = Court(club=club, id=court_title, title=court_title, service=service)
    return Slot(court=court, starts_at=datetime(DAY.year, DAY.month, DAY.day, hour), length_min=60, price=price)


@pytest.mark.parametrize('arg', ['2026-12-12', '2026-12-12.', '«2026-12-12»', '"2026-12-12",'])
def test_parse_day(arg):
    assert parse_day([arg], today=TODAY) == DAY


@pytest.mark.parametrize(
    ('args', 'error'),
    [
        ([], 'Укажи дату'),
        (['12.12'], 'Не понял дату «12.12»'),
        (['2026-12-06'], '06.12.2026 уже прошло'),
        (['2027-02-01'], 'Дальше 31.01.2027 запись не открывается.'),
    ],
)
def test_parse_day_rejects_bad_input(args, error):
    with pytest.raises(ValueError, match=error):
        parse_day(args, today=TODAY)


def test_parse_day_accepts_the_last_day_of_next_month():
    assert parse_day(['2027-01-31'], today=TODAY) == date(2027, 1, 31)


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


def test_format_day_groups_slots_by_club():
    slots = [slot(CLAY, 'Корт №2', 7, 3600), slot(HARD, 'Корт №1', 7), slot(CLAY, 'Корт №1', 22, 2900)]

    assert format_day(DAY, slots) == (
        '12.12 (сб), свободных слотов: 3\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ГРУНТ · до N человек\n'
        '07:00  Корт №2 — 3600₽\n'
        '22:00  Корт №1 — 2900₽\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ХАРД · до N человек\n'
        '07:00  Корт №1 — 3400₽'
    )


def test_format_day_without_slots_does_not_claim_the_reason():
    assert format_day(DAY, []) == '12.12 (сб): свободных кортов нет — всё занято или запись ещё не открыта.'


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

    assert format_users(users) == (
        'Пользователей: 3, активных: 1.\n'
        '1. Аня (@anya) — активен, с 11.12.2026\n'
        '2. Боря — заблокирован, с 12.12.2026\n'
        '3. Вика — выбыл (заблокировал бота), с 12.12.2026'
    )


def test_format_users_without_users():
    assert format_users([]) == 'Пользователей пока нет.'
