import asyncio
import logging
from operator import attrgetter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Chat, InaccessibleMessage
from telegram.error import BadRequest

from tennis_booking.bot.app import CourtsBot
from tennis_booking.bot_messages import DENIED, HELP, OWNER_HELP, START_FIRST, USERS_PER_PAGE, format_users
from tennis_booking.storage import UserStatus
from tests.bot.helpers import DAY, HARD, NOW, OWNER, USER, FakeService, add_users, any_club_answer, request, send, slot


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
    assert replies[-1] == any_club_answer(DAY, service.slots)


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


def button_labels(markup) -> list[tuple[str, str]]:
    return [(button.text, button.callback_data) for row in markup.inline_keyboard for button in row]


def test_users_lists_everyone_with_block_buttons(make_bot, storage):
    add_users(storage, UserStatus.ACTIVE, UserStatus.BLOCKED, UserStatus.LEFT)
    chat, call = request(make_bot().access.users, OWNER)

    asyncio.run(call)

    assert chat.texts == [format_users(storage.users(), 0)]
    assert button_labels(chat.markups[0]) == [
        ('Заблокировать: Игрок 1', 'block:1001:0'),
        ('Разблокировать: Игрок 2', 'unblock:1002:0'),
        ('Заблокировать: Игрок 3', 'block:1003:0'),  # выбыл: если вернётся по /start, будет заблокирован
    ]


def test_users_without_users_has_no_buttons(make_bot):
    chat, call = request(make_bot().access.users, OWNER)

    asyncio.run(call)

    assert chat.texts == [format_users([], 0)]
    assert chat.markups == [None]


def test_users_shows_the_first_page_and_a_button_to_the_next(make_bot, storage):
    add_users(storage, *[UserStatus.ACTIVE] * (USERS_PER_PAGE + 1))
    chat, call = request(make_bot().access.users, OWNER)

    asyncio.run(call)

    assert chat.texts == [format_users(storage.users(), 0)]
    labels = button_labels(chat.markups[0])
    assert labels[0] == ('Заблокировать: Игрок 1', 'block:1001:0')
    assert labels[USERS_PER_PAGE - 1 :] == [
        (f'Заблокировать: Игрок {USERS_PER_PAGE}', 'block:1015:0'),
        ('▶', 'users:1'),
    ]


def press(
    bot: CourtsBot, data: str, by: int = OWNER, button: str = 'user_button', edit_error: BadRequest | None = None
):
    """Нажатие кнопки `button` под старым, недоступным сообщением; `edit_error` — ответ Telegram на правку.

    Возвращает callback_query, правки сообщения — в `bot_edit`.
    """
    query = SimpleNamespace(
        from_user=SimpleNamespace(id=by),
        data=data,
        message=InaccessibleMessage(Chat(OWNER, Chat.PRIVATE), message_id=7),
        answer=AsyncMock(),
        bot_edit=AsyncMock(side_effect=edit_error),
    )
    context = SimpleNamespace(bot=SimpleNamespace(edit_message_text=query.bot_edit))
    asyncio.run(getattr(bot.access, button)(SimpleNamespace(callback_query=query), context))
    return query


def test_block_button_blocks_and_redraws_the_list(make_bot, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)

    query = press(make_bot(), f'block:{user}:0')

    assert storage.user_status(user) is UserStatus.BLOCKED
    query.answer.assert_awaited_once_with('Заблокирован')
    [call] = query.bot_edit.await_args_list
    assert call.args == (format_users(storage.users(), 0),)
    assert button_labels(call.kwargs['reply_markup']) == [('Разблокировать: Игрок 1', f'unblock:{user}:0')]


def test_unblock_button_makes_the_user_active(make_bot, storage):
    [user] = add_users(storage, UserStatus.BLOCKED)

    press(make_bot(), f'unblock:{user}:0')

    assert storage.active_users() == [user]


@pytest.mark.parametrize(('button', 'data'), [('user_button', 'block:1001:0'), ('users_page_button', 'users:0')])
def test_repeated_button_ignores_that_the_list_is_unchanged(make_bot, storage, button, data):
    [user] = add_users(storage, UserStatus.BLOCKED)
    unchanged = BadRequest('Bad Request: message is not modified: specified new message content is the same')

    query = press(make_bot(), data, button=button, edit_error=unchanged)

    assert storage.user_status(user) is UserStatus.BLOCKED
    query.answer.assert_awaited_once()
    query.bot_edit.assert_awaited_once()


def test_other_edit_errors_are_not_hidden(make_bot, storage):
    add_users(storage, UserStatus.ACTIVE)

    with pytest.raises(BadRequest, match='too long'):
        press(make_bot(), 'users:0', button='users_page_button', edit_error=BadRequest('Message is too long'))


def test_button_pressed_not_by_the_owner_changes_nothing(make_bot, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)

    query = press(make_bot(), f'block:{user}:0', by=user)

    assert storage.user_status(user) is UserStatus.ACTIVE
    query.bot_edit.assert_not_awaited()


@pytest.mark.parametrize(
    ('page', 'first', 'nav'), [(1, 16, [('◀', 'users:0'), ('▶', 'users:2')]), (2, 31, [('◀', 'users:1')])]
)
def test_page_button_shows_that_page(make_bot, storage, page, first, nav):
    add_users(storage, *[UserStatus.ACTIVE] * (2 * USERS_PER_PAGE + 1))

    query = press(make_bot(), f'users:{page}', button='users_page_button')

    query.answer.assert_awaited_once_with()
    [call] = query.bot_edit.await_args_list
    assert call.args == (format_users(storage.users(), page),)
    assert (call.kwargs['chat_id'], call.kwargs['message_id']) == (OWNER, 7)
    labels = button_labels(call.kwargs['reply_markup'])
    assert labels[0] == (f'Заблокировать: Игрок {first}', f'block:{1000 + first}:{page}')
    assert labels[-len(nav) :] == nav


def test_block_button_redraws_its_own_page(make_bot, storage):
    users = add_users(storage, *[UserStatus.ACTIVE] * (USERS_PER_PAGE + 1))

    query = press(make_bot(), f'block:{users[-1]}:1')

    [call] = query.bot_edit.await_args_list
    assert call.args == (format_users(storage.users(), 1),)
    assert button_labels(call.kwargs['reply_markup']) == [
        (f'Разблокировать: Игрок {USERS_PER_PAGE + 1}', f'unblock:{users[-1]}:1'),
        ('◀', 'users:0'),
    ]


def test_page_button_pressed_not_by_the_owner_changes_nothing(make_bot, storage):
    users = add_users(storage, *[UserStatus.ACTIVE] * (USERS_PER_PAGE + 1))

    query = press(make_bot(), 'users:1', by=users[0], button='users_page_button')

    query.answer.assert_awaited_once_with()
    query.bot_edit.assert_not_awaited()


def test_refusal_is_logged_without_telegram_id(caplog, make_bot, storage):
    caplog.set_level(logging.INFO, logger='tennis_booking')
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)

    send(make_bot().day_checks.courts, USER, ['2026-12-12'])

    assert 'Отказ заблокированному пользователю' in caplog.text
    assert str(USER) not in caplog.text
