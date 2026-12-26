import asyncio
from datetime import date
from operator import attrgetter

import pytest

from tennis_booking.bot.calendar_keyboard import calendar_keyboard
from tennis_booking.bot.menu import MENU
from tennis_booking.bot_messages import DENIED
from tennis_booking.models import Venue
from tennis_booking.storage import UserStatus
from tests.bot.helpers import NOW, OWNER, USER, FakeService, request, send

TODAY = NOW.date()


def tap(handler, chat_id: int, text: str):
    """Кнопка внизу: Telegram присылает её текст обычным сообщением."""
    chat, call = request(handler, chat_id)
    chat.message.text = text
    asyncio.run(call)
    return chat


@pytest.mark.parametrize('command', ['access.start', 'access.help'])
def test_start_and_help_bring_the_menu(make_bot, command):
    chat, call = request(attrgetter(command)(make_bot()), OWNER)
    asyncio.run(call)

    assert chat.markups == [MENU]
    assert [[button.text for button in row] for row in MENU.keyboard] == [
        ['Спартак', 'Связист', 'Любой клуб'],
        ['Статус', 'Справка'],
    ]


@pytest.mark.parametrize(
    ('text', 'venue', 'title', 'last'),
    [
        ('Спартак', Venue.SPARTAK, 'Спартак: выбери дату.', date(2027, 1, 31)),
        ('Связист', Venue.LUNDA, 'Связист: выбери дату.', date(2026, 12, 31)),
        ('Любой клуб', None, 'Оба клуба: выбери дату.', date(2027, 1, 31)),
    ],
)
def test_club_button_shows_the_calendar_of_its_club(make_bot, text, venue, title, last):
    bot = make_bot(FakeService(last=date(2027, 1, 31)), FakeService(last=date(2026, 12, 31)))

    chat = tap(bot.day_checks.club_button, OWNER, text)

    assert chat.texts == [title]
    assert chat.markups == [calendar_keyboard(venue, TODAY, TODAY, last)]


def test_lunda_button_of_a_kept_keyboard_shows_the_same_calendar(make_bot):
    bot = make_bot(FakeService(), FakeService(last=date(2026, 12, 31)))

    chat = tap(bot.day_checks.club_button, OWNER, 'Lunda')

    assert chat.texts == ['Связист: выбери дату.']
    assert chat.markups == [calendar_keyboard(Venue.LUNDA, TODAY, TODAY, date(2026, 12, 31))]
    assert 'Lunda' not in [button.text for row in MENU.keyboard for button in row]


def test_club_button_of_a_blocked_user_is_refused(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)

    chat = tap(make_bot().day_checks.club_button, USER, 'Связист')

    assert chat.texts == [DENIED]


def test_status_button_answers_like_status(make_bot):
    bot = make_bot()

    assert tap(bot.watch.status, OWNER, 'Статус').texts == send(bot.watch.status, OWNER)
