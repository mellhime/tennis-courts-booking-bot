from datetime import date, datetime

import pytest

from tennis_booking.bot_messages import (
    TELEGRAM_LIMIT,
    WatchAttempt,
    format_day,
    format_month_open,
    format_status,
    format_users,
    last_bookable_day,
    parse_day,
    split_message,
)
from tennis_booking.models import Club, MonthCheck
from tennis_booking.storage import User, UserStatus
from tests.bot.helpers import DAY, HARD, JANUARY, slot

TODAY = date(2026, 12, 7)
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')


@pytest.mark.parametrize(
    ('arg', 'day'),
    [
        ('2026-12-12', DAY),
        ('2026-12-12.', DAY),
        ('«2026-12-12»', DAY),
        ('"2026-12-12",', DAY),
        ('2027-01-31', date(2027, 1, 31)),  # последний день следующего месяца
    ],
)
def test_parse_day(arg, day):
    assert parse_day([arg], today=TODAY) == day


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


def test_format_month_open():
    first_slot = slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3))

    assert format_month_open(MonthCheck(month=JANUARY, first_slot=first_slot)) == (
        'Открылась запись на 01.2027.\n'
        'Первый найденный свободный слот: 03.01 (вс) 10:00, КРЫТЫЕ КОРТЫ ХАРД, Корт №1 — 3400₽ (до N человек)\n'
        'Все слоты на этот день: /courts 2027-01-03'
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

    assert format_users(users) == (
        'Пользователей: 3, активных: 1.\n'
        '1. Аня (@anya) — активен, с 11.12.2026\n'
        '2. Боря — заблокирован, с 12.12.2026\n'
        '3. Вика — выбыл (заблокировал бота), с 12.12.2026'
    )


def test_format_users_without_users():
    assert format_users([]) == 'Пользователей пока нет.'
