import asyncio
import logging
from datetime import datetime
from operator import attrgetter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tennis_booking.bot.access import users_keyboard
from tennis_booking.bot.app import CourtsBot
from tennis_booking.bot_messages import DENIED, HELP, OWNER_HELP, START_FIRST, format_users
from tennis_booking.storage import Storage, UserStatus
from tests.bot.helpers import DAY, HARD, NOW, OWNER, USER, Chat, FakeService, send, slot


def test_start_makes_a_user(make_bot, storage, caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')

    assert send(make_bot().access.start, USER) == [HELP]

    assert storage.user_status(USER) is UserStatus.ACTIVE
    assert storage.active_users() == [USER]
    assert '/start: новый пользователь' in caplog.text
    assert str(USER) not in caplog.text
    assert 'Аня' not in caplog.text and 'anya' not in caplog.text


@pytest.mark.parametrize('command', ['day_checks.courts', 'access.help', 'watch.status'])
def test_message_before_start_asks_for_start(command, make_bot, storage):
    service = FakeService()

    assert send(attrgetter(command)(make_bot(service)), USER, ['2026-12-12']) == [START_FIRST]

    assert service.days == []
    assert storage.user_status(USER) is None


def test_user_gets_free_slots(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = send(make_bot(service).day_checks.courts, USER, ['2026-12-12'])

    assert service.days == [DAY]
    assert replies[-1].startswith('12.12 (сб), свободных слотов: 1')


@pytest.mark.parametrize('command', ['access.start', 'day_checks.courts', 'access.help', 'watch.status'])
def test_blocked_user_is_denied(command, make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)
    service = FakeService()

    replies = send(attrgetter(command)(make_bot(service)), USER, ['2026-12-12'])

    assert replies == [DENIED]
    assert service.days == []
    assert storage.user_status(USER) is UserStatus.BLOCKED


def test_user_who_blocked_the_bot_is_active_again_only_after_start(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.LEFT)
    bot = make_bot()

    assert send(bot.access.help, USER) == [START_FIRST]
    assert storage.user_status(USER) is UserStatus.LEFT
    assert send(bot.access.start, USER) == [HELP]
    assert storage.user_status(USER) is UserStatus.ACTIVE


def test_repeated_start_keeps_the_user(make_bot, storage):
    bot = make_bot()
    send(bot.access.start, USER)

    assert send(bot.access.start, USER) == [HELP]
    assert storage.active_users() == [USER]


def test_owner_is_not_stored_as_a_user(make_bot, storage):
    assert send(make_bot().access.start, OWNER) == [OWNER_HELP]

    assert storage.user_status(OWNER) is None


def test_help_for_owner_mentions_users(make_bot):
    assert send(make_bot().access.help, OWNER) == [OWNER_HELP]
    assert '/users' in OWNER_HELP and '/users' not in HELP


def add_users(storage: Storage, *statuses: UserStatus) -> list[int]:
    """Пользователи 1001, 1002, … с этими статусами, в порядке прихода."""
    chat_ids = []
    for n, status in enumerate(statuses, start=1):
        storage.add_user(1000 + n, f'Игрок {n}', datetime(2026, 12, 11, 10, n))
        storage.set_user_status(1000 + n, status)
        chat_ids.append(1000 + n)
    return chat_ids


def button_labels(markup) -> list[tuple[str, str]]:
    return [(button.text, button.callback_data) for [button] in markup.inline_keyboard]


def test_users_lists_everyone_with_block_buttons(make_bot, storage):
    add_users(storage, UserStatus.ACTIVE, UserStatus.BLOCKED, UserStatus.LEFT)
    chat = Chat(OWNER)
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=OWNER), effective_message=chat.message)

    asyncio.run(make_bot().access.users(update, SimpleNamespace()))

    assert chat.texts == [format_users(storage.users())]
    assert button_labels(chat.markups[0]) == [
        ('Заблокировать: Игрок 1', 'block:1001'),
        ('Разблокировать: Игрок 2', 'unblock:1002'),
        ('Заблокировать: Игрок 3', 'block:1003'),  # выбыл: если вернётся по /start, будет заблокирован
    ]


def test_users_without_users_has_no_buttons(make_bot):
    chat = Chat(OWNER)
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=OWNER), effective_message=chat.message)

    asyncio.run(make_bot().access.users(update, SimpleNamespace()))

    assert chat.texts == ['Пользователей пока нет.']
    assert chat.markups == [None]


def press(bot: CourtsBot, data: str, by: int = OWNER, message: object = None) -> SimpleNamespace:
    """Нажатие кнопки под сообщением `message` (по умолчанию — устаревшим); возвращает callback_query."""
    query = SimpleNamespace(
        from_user=SimpleNamespace(id=by),
        data=data,
        message=message or SimpleNamespace(text='старый список', reply_markup=None),
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
    )
    asyncio.run(bot.access.user_button(SimpleNamespace(callback_query=query), SimpleNamespace()))
    return query


def test_block_button_blocks_and_redraws_the_list(make_bot, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)

    query = press(make_bot(), f'block:{user}')

    assert storage.user_status(user) is UserStatus.BLOCKED
    query.answer.assert_awaited_once_with('Заблокирован')
    [call] = query.edit_message_text.await_args_list
    assert call.args == (format_users(storage.users()),)
    assert button_labels(call.kwargs['reply_markup']) == [('Разблокировать: Игрок 1', f'unblock:{user}')]


def test_unblock_button_makes_the_user_active(make_bot, storage):
    [user] = add_users(storage, UserStatus.BLOCKED)

    press(make_bot(), f'unblock:{user}')

    assert storage.active_users() == [user]


def test_repeated_button_does_not_edit_an_unchanged_list(make_bot, storage):
    [user] = add_users(storage, UserStatus.BLOCKED)  # уже заблокирован, а кнопка в чате — старая
    current = SimpleNamespace(text=format_users(storage.users()), reply_markup=users_keyboard(storage.users()))

    query = press(make_bot(), f'block:{user}', message=current)

    assert storage.user_status(user) is UserStatus.BLOCKED
    query.answer.assert_awaited_once()
    query.edit_message_text.assert_not_awaited()


def test_button_pressed_not_by_the_owner_changes_nothing(make_bot, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)

    query = press(make_bot(), f'block:{user}', by=user)

    assert storage.user_status(user) is UserStatus.ACTIVE
    query.edit_message_text.assert_not_awaited()


def test_refusal_is_logged_without_telegram_id(caplog, make_bot, storage):
    caplog.set_level(logging.INFO, logger='tennis_booking')
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)

    send(make_bot().day_checks.courts, USER, ['2026-12-12'])

    assert 'Отказ заблокированному пользователю' in caplog.text
    assert str(USER) not in caplog.text
