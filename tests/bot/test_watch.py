import asyncio
from datetime import date

import pytest
from telegram.error import Forbidden, TimedOut

from tennis_booking.bot.watch import month_to_watch
from tennis_booking.bot_messages import WatchAttempt, format_month_open, format_status
from tennis_booking.models import MonthCheck
from tennis_booking.responses import ApiError
from tennis_booking.storage import UserStatus
from tests.bot.helpers import (
    HARD,
    JANUARY,
    NOW,
    OWNER,
    USER,
    WATCH_DAY,
    FakeService,
    Recipients,
    add_users,
    run_job,
    send,
    slot,
)

JANUARY_SLOT = slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3))


@pytest.mark.parametrize(
    ('today', 'month'),
    [
        (date(2026, 12, 1), JANUARY),
        (date(2026, 12, 31), JANUARY),
        (date(2027, 1, 1), date(2027, 2, 1)),
        (date(2027, 2, 28), date(2027, 3, 1)),
    ],
)
def test_month_to_watch(today, month):
    assert month_to_watch(today) == month


def test_watch_sends_nothing_while_month_is_closed(make_bot, storage):
    service = FakeService(now=WATCH_DAY)
    bot = make_bot(service)

    assert run_job(bot.watch.watch_next_month) == []
    assert service.months == [JANUARY]
    assert storage.notified_at(JANUARY) is None
    assert send(bot.watch.status, OWNER) == [
        format_status(JANUARY, None, False, WatchAttempt(at=WATCH_DAY, month=JANUARY, error=None))
    ]


def test_watch_notifies_once_when_month_opens(make_bot, storage):
    service = FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT)
    bot = make_bot(service)

    first = run_job(bot.watch.watch_next_month)
    second = run_job(bot.watch.watch_next_month)

    assert first == [format_month_open(MonthCheck(month=JANUARY, first_slot=JANUARY_SLOT))]
    assert second == []
    assert service.months == [JANUARY]  # после уведомления месяц больше не проверяем
    assert storage.notified_at(JANUARY) == WATCH_DAY
    assert send(bot.watch.status, OWNER) == [format_status(JANUARY, WATCH_DAY, False, None)]


def test_unsent_notification_is_retried_without_checking_the_month_again(make_bot, storage):
    service = FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT)
    bot = make_bot(service)

    assert run_job(bot.watch.watch_next_month, failures=1) == []

    assert storage.notified_at(JANUARY) == WATCH_DAY
    assert send(bot.watch.status, OWNER) == [format_status(JANUARY, WATCH_DAY, True, None)]
    assert run_job(bot.watch.watch_next_month) == [
        format_month_open(MonthCheck(month=JANUARY, first_slot=JANUARY_SLOT))
    ]
    assert service.months == [JANUARY]  # повтор — из очереди, без запроса к API
    assert storage.undelivered(JANUARY) == []


def test_failed_recipient_does_not_block_the_others_and_gets_only_a_retry(make_bot, storage):
    service = FakeService(now=WATCH_DAY)
    bot = make_bot(service)
    storage.mark_notified(JANUARY, WATCH_DAY, 'Открылась запись на 01.2027.', [OWNER, USER])
    recipients = Recipients(errors={OWNER: [TimedOut()]})  # первому в очереди отправка падает один раз

    asyncio.run(bot.watch.watch_next_month(recipients.context))
    assert recipients.received == [USER]
    assert [delivery.chat_id for delivery in storage.undelivered(JANUARY)] == [OWNER]

    asyncio.run(bot.watch.watch_next_month(recipients.context))
    assert recipients.received == [USER, OWNER]  # второму — без дубля
    assert service.months == []  # месяц уже открыт: только очередь, без запросов к API


def test_month_notification_goes_to_the_owner_and_active_users_only(make_bot, storage):
    [active, _, _] = add_users(storage, UserStatus.ACTIVE, UserStatus.BLOCKED, UserStatus.LEFT)
    bot = make_bot(FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT))
    recipients = Recipients()

    asyncio.run(bot.watch.watch_next_month(recipients.context))

    assert recipients.received == [OWNER, active]


def test_recipient_who_blocked_the_bot_leaves_and_is_not_retried(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    bot = make_bot(FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT))
    recipients = Recipients(errors={USER: [Forbidden('Forbidden: bot was blocked by the user')]})

    asyncio.run(bot.watch.watch_next_month(recipients.context))

    assert recipients.received == [OWNER]
    assert storage.undelivered(JANUARY) == []
    assert storage.user_status(USER) is UserStatus.LEFT


def test_unsent_notification_is_not_retried_after_blocking(make_bot, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    bot = make_bot(FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT))
    asyncio.run(bot.watch.watch_next_month(Recipients(errors={user: [TimedOut()]}).context))  # ждёт повтора через час

    storage.set_user_status(user, UserStatus.BLOCKED)
    retry = Recipients()
    asyncio.run(bot.watch.watch_next_month(retry.context))

    assert retry.received == []


def test_unexpected_watch_error_is_reported_by_status(make_bot, storage):
    bot = make_bot(FakeService(now=WATCH_DAY, error=ValueError('Expecting value: line 1 column 1 (char 0)')))

    with pytest.raises(ValueError):  # в лог с трейсбеком — через on_error
        run_job(bot.watch.watch_next_month)

    assert storage.notified_at(JANUARY) is None
    assert send(bot.watch.status, OWNER) == [
        format_status(
            JANUARY,
            None,
            False,
            WatchAttempt(at=WATCH_DAY, month=JANUARY, error='Expecting value: line 1 column 1 (char 0)'),
        )
    ]


def test_watch_api_error_is_not_a_notification(make_bot, storage, caplog):
    bot = make_bot(FakeService(now=WATCH_DAY, error=ApiError('1C: Сервер временно не доступен')))

    assert run_job(bot.watch.watch_next_month) == []
    assert storage.notified_at(JANUARY) is None
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert 'Сервер временно не доступен' in warning.getMessage()
    assert send(bot.watch.status, OWNER) == [
        format_status(
            JANUARY, None, False, WatchAttempt(at=WATCH_DAY, month=JANUARY, error='1C: Сервер временно не доступен')
        )
    ]
