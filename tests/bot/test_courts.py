import asyncio
import logging
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import Forbidden, TimedOut

from tennis_booking.bot_messages import FAILED, format_day
from tennis_booking.responses import ApiError
from tennis_booking.storage import UserStatus
from tests.bot.helpers import DAY, HARD, NOW, OWNER, USER, FakeService, add_users, request, run_job, send, slot


def test_courts_replies_with_free_slots(make_bot, storage, caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'])

    assert service.days == [DAY]
    assert replies == ['Проверяю 12.12 (сб), это до полуминуты…', format_day(DAY, service.slots)]
    assert storage.pending() == []
    assert [r.getMessage().split(' за ')[0] for r in caplog.records] == [
        '/courts 2026-12-12: проверяю',
        '/courts 2026-12-12: 1 слотов',
    ]


def test_courts_explains_bad_date_without_calling_api(make_bot, storage):
    service = FakeService()

    replies = send(make_bot(service).day_checks.courts, OWNER, ['завтра'])

    assert service.days == []
    assert replies == ['Не понял дату «завтра». Формат: /courts 2026-12-12']
    assert storage.pending() == []


def test_courts_reports_api_error(make_bot, storage, caplog):
    service = FakeService(error=ApiError('1C: Сервер временно не доступен'))

    replies = send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'])

    assert replies[-1] == 'Не удалось получить расписание: 1C: Сервер временно не доступен\nПопробуй позже.'
    assert storage.pending() == []
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert 'Сервер временно не доступен' in warning.getMessage()


def test_courts_explains_day_that_passed_while_waiting_for_api(make_bot, storage, caplog):
    service = FakeService(error=ValueError('12.12.2026 уже прошло'))  # /courts в 23:57, очередь к API — до полуночи

    replies = send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'])

    assert replies[-1] == '12.12.2026 уже прошло'
    assert storage.pending() == []
    assert not [r for r in caplog.records if r.levelname == 'ERROR']


def test_check_interrupted_before_the_answer_stays_pending(make_bot, storage):
    service = FakeService(error=asyncio.CancelledError())  # бота остановили посреди проверки

    with pytest.raises(asyncio.CancelledError):
        send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'])

    [check] = storage.pending()
    assert (check.chat_id, check.day) == (OWNER, DAY)


def test_unexpected_error_in_check_is_answered_and_not_pending(make_bot, storage, caplog):
    bot = make_bot(FakeService(error=RuntimeError('сломалось внутри')))

    replies = send(bot.day_checks.courts, OWNER, ['2026-12-12'])

    assert replies == ['Проверяю 12.12 (сб), это до полуминуты…', FAILED]
    assert storage.pending() == []
    [record] = caplog.records
    assert record.levelname == 'ERROR' and str(record.exc_info[1]) == 'сломалось внутри'


def test_telegram_timeout_on_intro_is_answered_and_not_pending(make_bot, storage):
    service = FakeService()

    replies = send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'], failures=1)  # 09.12: «Проверяю…» не ушло

    assert service.days == []
    assert replies == [FAILED]
    assert storage.pending() == []


def test_check_without_any_answer_stays_pending(make_bot, storage, caplog):
    # не ушло даже FAILED — повторим после рестарта; в on_error не пробрасываем, иначе он отправил бы FAILED ещё раз
    replies = send(make_bot().day_checks.courts, OWNER, ['2026-12-12'], failures=2)

    assert replies == []
    assert len(storage.pending()) == 1
    assert [r.getMessage() for r in caplog.records if r.levelname == 'ERROR'] == [
        '/courts 2026-12-12: необработанная ошибка',
        '/courts 2026-12-12: не ушёл даже ответ об ошибке, повторю после старта',
    ]


def test_restart_repeats_interrupted_check_and_answers(make_bot, storage):
    storage.add_pending(OWNER, DAY)
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = run_job(make_bot(service).day_checks.resume_pending, data=storage.pending())

    assert service.days == [DAY]
    assert replies == ['Бот перезапускался, повторяю проверку на 12.12 (сб)…', format_day(DAY, service.slots)]
    assert storage.pending() == []


def test_restart_drops_interrupted_check_for_a_past_day(make_bot, storage):
    storage.add_pending(OWNER, date(2026, 12, 6))
    service = FakeService()

    replies = run_job(make_bot(service).day_checks.resume_pending, data=storage.pending())

    assert service.days == []
    assert replies == ['Бот перезапускался, проверка на 06.12 (вс) не завершилась, а дата уже прошла.']
    assert storage.pending() == []


def test_restart_failure_of_one_check_does_not_stop_the_others(make_bot, storage, caplog):
    past = storage.add_pending(OWNER, date(2026, 12, 6))
    storage.add_pending(OWNER, DAY)

    replies = run_job(
        make_bot().day_checks.resume_pending, failures=1, data=storage.pending()
    )  # не ушло сообщение о прошедшей дате

    assert replies == ['Бот перезапускался, повторяю проверку на 12.12 (сб)…', format_day(DAY, [])]
    assert storage.pending() == [past]  # без ответа — повторим при следующем старте
    [record] = [r for r in caplog.records if r.levelname == 'ERROR']
    assert isinstance(record.exc_info[1], TimedOut)


@pytest.mark.parametrize(
    ('status', 'after'),
    [
        (UserStatus.ACTIVE, UserStatus.LEFT),
        (UserStatus.BLOCKED, UserStatus.BLOCKED),  # владелец заблокировал, пока шла проверка: /start не вернёт доступ
    ],
)
def test_courts_of_a_user_who_blocked_the_bot_is_dropped(make_bot, storage, status, after):
    [user] = add_users(storage, status)
    check = storage.add_pending(user, DAY)
    blocked = SimpleNamespace(send_message=AsyncMock(side_effect=Forbidden('Forbidden: bot was blocked by the user')))

    asyncio.run(make_bot().day_checks._check_day(blocked, check, 'Проверяю 12.12 (сб)…'))

    assert storage.pending() == []  # не повторять после старта
    assert storage.user_status(user) is after


def test_user_blocked_during_courts_gets_no_answer(make_bot, storage, caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')
    [user] = add_users(storage, UserStatus.ACTIVE)
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])
    chat, call = request(make_bot(service).day_checks.courts, user, ['2026-12-12'])
    send_message = chat.bot.send_message.side_effect

    async def block_after_intro(chat_id: int, text: str) -> None:  # владелец нажал «Заблокировать», пока шла проверка
        await send_message(chat_id, text)
        storage.set_user_status(user, UserStatus.BLOCKED)

    chat.bot.send_message.side_effect = block_after_intro
    asyncio.run(call)

    assert service.days == [DAY]
    assert chat.texts == ['Проверяю 12.12 (сб), это до полуминуты…']
    assert storage.pending() == []
    assert caplog.records[-1].getMessage().endswith('у пользователя больше нет доступа, ответ не отправляю')


@pytest.mark.parametrize('day', [DAY, date(2026, 12, 6)])  # повтор и сообщение о прошедшей дате
def test_restart_drops_interrupted_check_of_a_blocked_user_silently(make_bot, storage, day):
    [user] = add_users(storage, UserStatus.BLOCKED)
    storage.add_pending(user, day)
    service = FakeService()

    replies = run_job(make_bot(service).day_checks.resume_pending, data=storage.pending())  # в чат владельца

    assert replies == []
    assert service.days == []
    assert storage.pending() == []


def run_together(*calls) -> None:
    async def together() -> None:
        await asyncio.gather(*calls)

    asyncio.run(together())


def test_second_courts_while_the_first_is_running_is_refused(make_bot, storage):
    service = FakeService()
    bot = make_bot(service)
    first, first_call = request(bot.day_checks.courts, OWNER, ['2026-12-12'])
    second, second_call = request(bot.day_checks.courts, OWNER, ['2026-12-13'])

    run_together(first_call, second_call)

    assert service.days == [DAY]
    assert first.texts[-1] == format_day(DAY, [])
    assert second.texts == ['Ещё проверяю 12.12 (сб), дождись ответа.']
    assert storage.pending() == []


def test_checks_of_different_users_are_not_refused(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    service = FakeService()
    bot = make_bot(service)
    _, owner_call = request(bot.day_checks.courts, OWNER, ['2026-12-12'])
    _, user_call = request(bot.day_checks.courts, USER, ['2026-12-13'])

    run_together(owner_call, user_call)

    assert sorted(service.days) == [DAY, date(2026, 12, 13)]


def test_next_courts_is_accepted_after_a_failed_check(make_bot):
    service = FakeService(error=RuntimeError('сломалось внутри'))
    bot = make_bot(service)
    assert send(bot.day_checks.courts, OWNER, ['2026-12-12'])[-1] == FAILED

    service.error = None

    assert send(bot.day_checks.courts, OWNER, ['2026-12-13'])[-1] == format_day(date(2026, 12, 13), [])
