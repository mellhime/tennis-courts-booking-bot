import asyncio
from datetime import date

from tennis_booking.bot.calendar_keyboard import calendar_keyboard
from tennis_booking.bot_messages import DENIED, VenueDay, format_day
from tennis_booking.models import Venue
from tennis_booking.sources import ApiError
from tennis_booking.storage import UserStatus
from tests.bot.helpers import DAY, NOW, OWNER, USER, FakeService, any_club_answer, press, request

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

    assert texts == ['Lunda: выбери дату.']
    assert markups == [calendar_keyboard(Venue.LUNDA, TODAY, TODAY, date(2026, 12, 31))]


def test_calendar_says_when_the_last_day_is_unknown(make_bot):
    lunda = FakeService(error=ApiError('Lunda ответила HTTP 400'))

    texts, markups = calendar_reply(make_bot(FakeService(), lunda).day_checks.courts, [])

    assert texts == ['Не удалось узнать, до какого дня открыта запись: Lunda ответила HTTP 400\nПопробуй позже.']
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


def test_second_tap_on_the_same_arrow_does_not_edit_the_message(make_bot):
    january = calendar_keyboard(Venue.LUNDA, date(2027, 1, 1), TODAY, date(2027, 1, 31))

    pressed = press(make_bot().day_checks.month_button, OWNER, 'cal:lunda:2027-01:2027-01-31', keyboard=january)

    assert pressed.edited == []  # Telegram ответил бы «message is not modified»
    assert pressed.answered == 1


def test_buttons_of_an_inaccessible_old_message_answer_in_the_chat(make_bot, storage):
    service = FakeService()
    storage.add_user(USER, 'Аня', NOW)
    storage.set_user_status(USER, UserStatus.BLOCKED)
    bot = make_bot(service)

    checked = press(bot.day_checks.day_button, OWNER, 'day:spartak:2026-12-12', accessible=False)
    passed = press(bot.day_checks.day_button, OWNER, 'day:any:2026-12-06', accessible=False)
    denied = press(bot.day_checks.day_button, USER, 'day:any:2026-12-12', accessible=False)
    month = press(bot.day_checks.month_button, OWNER, 'cal:any:2027-01:2027-01-31', accessible=False)

    assert checked.texts[-1] == format_day(DAY, [VenueDay(Venue.SPARTAK, [])])
    assert passed.texts == ['06.12.2026 уже прошло']
    assert denied.texts == [DENIED]
    assert month.edited == [calendar_keyboard(None, date(2027, 1, 1), TODAY, date(2027, 1, 31))]
    assert service.days == [DAY]
