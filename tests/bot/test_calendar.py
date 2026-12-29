import asyncio
from datetime import date

import httpx
import pytest
from telegram.error import BadRequest

from tennis_booking.bot.calendar_keyboard import calendar_keyboard
from tennis_booking.bot_messages import DENIED, LAST_DAY_UNKNOWN, VenueDay, format_day
from tennis_booking.models import Venue
from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda.api import LundaApi
from tennis_booking.sources.lunda.source import LundaSource
from tennis_booking.storage import UserStatus
from tests.bot.helpers import DAY, NOW, OWNER, USER, FakeService, any_club_answer, press, request
from tests.sources.lunda.samples import SETTINGS

TODAY = NOW.date()


def calendar_reply(handler, args: list[str]) -> tuple[list[str], list[object]]:
    chat, call = request(handler, OWNER, args)
    asyncio.run(call)
    return chat.texts, chat.markups


def test_courts_without_a_date_shows_a_calendar_up_to_the_latest_last_day(make_bot):
    service, lunda = FakeService(last=date(2027, 1, 31)), FakeService(last=date(2026, 12, 31))

    texts, markups = calendar_reply(make_bot(service, lunda).day_checks.courts, [])

    assert texts == ['Оба клуба: выбери дату.']
    assert markups == [calendar_keyboard(None, TODAY, TODAY, date(2027, 1, 31))]
    assert service.days == lunda.days == []


def test_calendar_of_one_club_uses_its_last_day(make_bot):
    lunda = FakeService(last=date(2026, 12, 31))

    texts, markups = calendar_reply(make_bot(FakeService(), lunda).day_checks.courts, ['lunda'])

    assert texts == ['Связист: выбери дату.']
    assert markups == [calendar_keyboard(Venue.LUNDA, TODAY, TODAY, date(2026, 12, 31))]


@pytest.mark.parametrize(
    ('error', 'logged'),
    [
        (ApiError('«Связист» ответил HTTP 400'), 'ApiError: «Связист» ответил HTTP 400'),
        (TimeoutError(), 'TimeoutError: '),
    ],
)
def test_calendar_says_when_the_last_day_is_unknown(make_bot, caplog, error, logged):
    lunda = FakeService(error=error)

    texts, markups = calendar_reply(make_bot(FakeService(), lunda).day_checks.courts, [])

    assert texts == ['Не удалось узнать, до какого дня открыта запись. Попробуй позже.']
    assert markups == [None]
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert warning.getMessage() == f'/courts any: календарь без последнего дня записи: {logged}'


def test_calendar_says_when_the_lunda_response_is_corrupted(make_bot):
    # stream, а не content: content httpx распаковывает уже в конструкторе Response, а не в запросе клиента
    response = httpx.Response(200, headers={'Content-Encoding': 'gzip'}, stream=httpx.ByteStream(b'not gzip'))
    api = LundaApi(SETTINGS, request_delay=0, transport=httpx.MockTransport(lambda request: response))

    texts, markups = calendar_reply(make_bot(lunda=LundaSource(api, now=lambda: NOW)).day_checks.courts, ['lunda'])

    assert texts == ['Не удалось узнать, до какого дня открыта запись. Попробуй позже.']
    assert markups == [None]


def test_month_button_redraws_the_same_message(make_bot):
    pressed = press(make_bot().day_checks.month_button, OWNER, 'cal:lunda:2027-01:2027-01-31')

    assert pressed.edited == [calendar_keyboard(Venue.LUNDA, date(2027, 1, 1), TODAY, date(2027, 1, 31))]
    assert pressed.answered == 1


def test_day_button_checks_the_day_of_its_club(make_bot, storage):
    service, lunda = FakeService(), FakeService()

    pressed = press(make_bot(service, lunda).day_checks.day_button, OWNER, 'day:lunda:2026-12-12')

    assert (service.days, lunda.days) == ([], [DAY])
    assert pressed.texts == ['Проверяю 12.12 (сб), это до полуминуты…', format_day(DAY, [VenueDay(Venue.LUNDA, [])])]
    assert pressed.answered == 1
    assert storage.pending() == []


def test_day_button_of_any_club_checks_every_club(make_bot):
    service, lunda = FakeService(), FakeService()

    pressed = press(make_bot(service, lunda).day_checks.day_button, OWNER, 'day:any:2026-12-12')

    assert service.days == lunda.days == [DAY]
    assert pressed.texts[-1] == any_club_answer(DAY)


def test_day_button_of_a_yesterday_calendar_says_the_day_passed(make_bot):
    service = FakeService()

    pressed = press(make_bot(service).day_checks.day_button, OWNER, 'day:any:2026-12-06')

    assert pressed.texts == ['06.12.2026 уже прошло']
    assert service.days == []


def test_calendar_buttons_of_a_blocked_user_are_refused(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)
    service = FakeService()
    bot = make_bot(service)

    day = press(bot.day_checks.day_button, USER, 'day:any:2026-12-12')
    month = press(bot.day_checks.month_button, USER, 'cal:any:2027-01:2027-01-31')

    assert day.texts == month.texts == [DENIED]
    assert service.days == [] and month.edited == []
    assert day.answered == month.answered == 1


def test_second_tap_on_the_same_arrow_ignores_that_the_calendar_is_unchanged(make_bot):
    unchanged = BadRequest('Bad Request: message is not modified: specified new message content is the same')

    pressed = press(make_bot().day_checks.month_button, OWNER, 'cal:lunda:2027-01:2027-01-31', edit_error=unchanged)

    assert len(pressed.edited) == 1
    assert pressed.answered == 1


def test_buttons_of_an_inaccessible_old_message_answer_in_the_chat(make_bot, storage):
    service = FakeService()
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)
    bot = make_bot(service)

    checked = press(bot.day_checks.day_button, OWNER, 'day:spartak:2026-12-12')
    passed = press(bot.day_checks.day_button, OWNER, 'day:any:2026-12-06')
    denied = press(bot.day_checks.day_button, USER, 'day:any:2026-12-12')
    month = press(bot.day_checks.month_button, OWNER, 'cal:any:2027-01:2027-01-31')

    assert checked.texts[-1] == format_day(DAY, [VenueDay(Venue.SPARTAK, [])])
    assert passed.texts == ['06.12.2026 уже прошло']
    assert denied.texts == [DENIED]
    assert month.edited == [calendar_keyboard(None, date(2027, 1, 1), TODAY, date(2027, 1, 31))]
    assert service.days == [DAY]


def test_pick_button_sends_the_calendar_of_its_club_on_the_month_of_the_notification(make_bot):
    lunda = FakeService(last=date(2027, 1, 20))

    pressed = press(make_bot(FakeService(), lunda).day_checks.pick_button, OWNER, 'pick:lunda:2027-01')

    assert pressed.texts == ['Связист: выбери дату.']
    assert pressed.markups == [calendar_keyboard(Venue.LUNDA, date(2027, 1, 1), TODAY, date(2027, 1, 20))]
    assert pressed.edited == []  # уведомление остаётся как было
    assert pressed.answered == 1


def test_pick_button_of_a_passed_month_opens_the_current_one(make_bot):
    pressed = press(make_bot().day_checks.pick_button, OWNER, 'pick:spartak:2026-11')

    assert pressed.texts == ['Спартак: выбери дату.']
    assert pressed.markups == [calendar_keyboard(Venue.SPARTAK, TODAY, TODAY, date(2027, 1, 31))]


def test_pick_button_of_a_blocked_user_is_refused(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)

    pressed = press(make_bot().day_checks.pick_button, USER, 'pick:lunda:2027-01')

    assert pressed.texts == [DENIED]
    assert pressed.markups == [None]
    assert pressed.answered == 1


def test_pick_button_reports_an_api_error_like_the_courts_calendar(make_bot):
    bot = make_bot(FakeService(), FakeService(error=ApiError('«Связист» ответил HTTP 400')))

    pressed = press(bot.day_checks.pick_button, OWNER, 'pick:lunda:2027-01')

    assert pressed.texts == [LAST_DAY_UNKNOWN]  # без подробностей: они — в логе
    assert pressed.markups == [None]
    assert (pressed.texts, pressed.markups) == calendar_reply(bot.day_checks.courts, ['lunda'])
