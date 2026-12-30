import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from telegram.error import Forbidden, TimedOut

from tennis_booking.bot.app import CourtsBot
from tennis_booking.bot.day_watch import WATCHED_DAYS_LIMIT, slot_key, unwatch_keyboard, watch_keyboard
from tennis_booking.bot_messages import (
    DENIED,
    TELEGRAM_LIMIT,
    format_already_watching,
    format_new_slots,
    format_watch_added,
    format_watch_limit,
)
from tennis_booking.models import Slot, Venue
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet
from tennis_booking.storage import Storage, UserStatus, Watcher
from tests.bot.helpers import DAY, HARD, NOW, OWNER, STADIUM, FakeService, Press, add_users, press, slot

NEXT_DAY = date(2026, 12, 13)
MORNING = slot(HARD, 'Корт №1', 9)
NOON = slot(HARD, 'Корт №1', 12)
EVENING = slot(HARD, 'Корт №2', 20)
BLOCKED_BOT = Forbidden('Forbidden: bot was blocked by the user')


class Club(FakeService):
    """Клуб, у которого на каждую дату свой ответ: слоты или исключение; без ответа — всё занято."""

    def __init__(self, now: datetime = NOW) -> None:
        super().__init__(now=now)
        self.answers: dict[date, list[Slot] | Exception] = {}

    def slots_on(self, day: date) -> list[Slot]:
        self.days.append(day)
        answer = self.answers.get(day, [])
        if isinstance(answer, Exception):
            raise answer
        return answer


class Telegram:
    """Отправка: `sent` — что ушло и кому, `errors` — чем по очереди падают отправки в чат (None — уходит),
    `on_send` — что происходит, пока сообщение уходит (в потоке event loop, как нажатие кнопки)."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.options: list[dict[str, object]] = []
        self.errors: dict[int, list[Exception | None]] = {}
        self.on_send: Callable[[], None] = lambda: None

    async def send_message(self, chat_id: int, text: str, **options: object) -> None:
        if self.errors.get(chat_id) and (error := self.errors[chat_id].pop(0)):
            raise error
        self.on_send()
        self.sent.append((chat_id, text))
        self.options.append(options)


@pytest.fixture
def club() -> Club:
    return Club()


@pytest.fixture
def telegram() -> Telegram:
    return Telegram()


@pytest.fixture
def bot(make_bot, club) -> CourtsBot:
    return make_bot(club)


def run_round(bot: CourtsBot, telegram: Telegram, venue: Venue = Venue.SPARTAK) -> list[tuple[int, str]]:
    """Один круг слежения клуба; возвращает отправленное именно в нём."""
    before = len(telegram.sent)
    asyncio.run(bot.day_watch.watch_days(SimpleNamespace(bot=telegram, job=SimpleNamespace(data=venue))))
    return telegram.sent[before:]


def follow(storage: Storage, chat_id: int, seen: list[Slot] | None, day: date = DAY) -> None:
    """Слежение за датой «Спартака»; `seen` — слоты, о которых человек уже знает, None — ещё не запомнили."""
    storage.watch(chat_id, day, [Venue.SPARTAK], limit=3)
    if seen is not None:
        storage.save_seen(chat_id, Venue.SPARTAK, day, [slot_key(known) for known in seen])


def seen_by(storage: Storage, chat_id: int, day: date = DAY) -> frozenset[str] | None:
    [seen] = [watcher.seen for watcher in storage.watchers(Venue.SPARTAK, day) if watcher.chat_id == chat_id]
    return seen


def keys(*slots: Slot) -> frozenset[str]:
    return frozenset(slot_key(known) for known in slots)


def news(*slots: Slot, day: date = DAY) -> str:
    return format_new_slots(Venue.SPARTAK, day, list(slots))


def errors_in(caplog) -> list[str]:
    """Круг не пробрасывает исключения, поэтому «ничего не ушло» проверяется вместе с пустым списком ошибок."""
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


def test_slot_key_format_is_fixed_because_keys_are_stored():
    assert slot_key(slot(HARD, 'Корт №1', 9)) == 'hard/Корт №1/2026-12-12T09:00'


def test_slot_key_ignores_price_and_tariff_but_not_club_court_and_time():
    other_tariff = replace(MORNING.court.service, id='hard-big', title='от N человек', price=5000)
    repriced = replace(MORNING, price=5000, court=replace(MORNING.court, service=other_tariff))

    assert slot_key(repriced) == slot_key(MORNING)
    others = [slot(HARD, 'Корт №1', 10), slot(HARD, 'Корт №2', 9), slot(STADIUM, 'Корт №1', 9)]
    assert len(keys(MORNING, *others)) == 4


def test_first_round_remembers_silently(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=None)
    club.answers[DAY] = [MORNING, NOON]

    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) == keys(MORNING, NOON)
    assert errors_in(caplog) == []


def test_new_slot_is_reported_once(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[MORNING])
    club.answers[DAY] = [MORNING, NOON]

    assert run_round(bot, telegram) == [(OWNER, news(NOON))]  # только новый слот
    assert run_round(bot, telegram) == []
    assert telegram.options[0]['parse_mode'] == 'HTML'
    assert telegram.options[0]['link_preview_options'].is_disabled


def test_first_free_slot_of_a_fully_booked_day_is_reported(bot, club, telegram, storage):
    follow(storage, OWNER, seen=None)
    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) == frozenset()  # «всё занято» — это тоже запомнили

    club.answers[DAY] = [EVENING]

    assert run_round(bot, telegram) == [(OWNER, news(EVENING))]


def test_slot_that_was_taken_and_freed_is_reported_again(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[MORNING, NOON])
    club.answers[DAY] = [MORNING]
    assert run_round(bot, telegram) == []

    club.answers[DAY] = [MORNING, NOON]

    assert run_round(bot, telegram) == [(OWNER, news(NOON))]


@pytest.mark.parametrize('failure', [ApiError('1С недоступна'), TimeoutError('timed out')])
def test_club_failure_is_not_a_fully_booked_day(bot, club, telegram, storage, caplog, failure):
    follow(storage, OWNER, seen=[MORNING, NOON])

    club.answers[DAY] = failure
    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) == keys(MORNING, NOON)
    [warning] = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert warning.levelname == 'WARNING' and str(failure) in warning.getMessage()

    club.answers[DAY] = [MORNING, NOON]  # клуб ответил то же, что до сбоя
    assert run_round(bot, telegram) == []

    club.answers[DAY] = [MORNING, NOON, EVENING]
    assert run_round(bot, telegram) == [(OWNER, news(EVENING))]


def test_first_remembering_waits_for_a_successful_round(bot, club, telegram, storage):
    follow(storage, OWNER, seen=None)
    club.answers[DAY] = ApiError('1С недоступна')
    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) is None

    club.answers[DAY] = [MORNING]

    assert run_round(bot, telegram) == []  # первый удачный круг — тоже без сообщения
    assert seen_by(storage, OWNER) == keys(MORNING)


def test_all_slots_are_reported_when_booking_opens(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=None)
    club.answers[DAY] = NotOpenYet(date(2026, 12, 11))
    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) == frozenset()
    assert errors_in(caplog) == []

    club.answers[DAY] = [MORNING, EVENING]

    assert run_round(bot, telegram) == [(OWNER, news(MORNING, EVENING))]


def test_price_change_is_silent(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=[MORNING])
    club.answers[DAY] = [replace(MORNING, price=9900)]

    assert run_round(bot, telegram) == []
    assert errors_in(caplog) == []


def test_unsent_notification_is_retried_with_slots_that_are_still_free(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=[MORNING])
    club.answers[DAY] = [MORNING, NOON, EVENING]
    telegram.errors[OWNER] = [TimedOut()]

    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) == keys(MORNING)
    assert [record.levelname for record in caplog.records if record.levelno >= logging.WARNING] == ['WARNING']

    club.answers[DAY] = [MORNING, EVENING]  # полуденный слот успели занять

    assert run_round(bot, telegram) == [(OWNER, news(EVENING))]


def test_partly_sent_notification_is_repeated_whole(bot, club, telegram, storage):
    many = [slot(HARD, f'Корт №{n} с длинным названием', hour) for hour in range(7, 23) for n in range(1, 11)]
    follow(storage, OWNER, seen=[])
    club.answers[DAY] = many
    telegram.errors[OWNER] = [None, TimedOut()]  # первая часть ушла, вторая — нет

    assert len(run_round(bot, telegram)) == 1
    assert seen_by(storage, OWNER) == frozenset()

    parts = [text for _, text in run_round(bot, telegram)]
    assert len(parts) > 1 and all(len(part) <= TELEGRAM_LIMIT for part in parts)
    assert '\n'.join(parts) == news(*many)
    assert seen_by(storage, OWNER) == keys(*many)


def test_user_who_blocked_the_bot_leaves_and_loses_all_watches(bot, club, telegram, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    follow(storage, user, seen=[])
    follow(storage, user, seen=[], day=NEXT_DAY)
    club.answers[DAY] = [MORNING]
    telegram.errors[user] = [BLOCKED_BOT]

    assert run_round(bot, telegram) == []
    assert storage.user_status(user) is UserStatus.LEFT
    assert storage.watches(user) == {}


def test_owner_who_blocked_the_bot_loses_all_watches(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[])
    follow(storage, OWNER, seen=[], day=NEXT_DAY)
    club.answers[DAY] = [MORNING]
    telegram.errors[OWNER] = [BLOCKED_BOT]

    assert run_round(bot, telegram) == []
    assert storage.watches(OWNER) == {}


@pytest.mark.parametrize(
    'interrupt',
    [
        lambda storage, chat_id: storage.unwatch(chat_id, DAY),
        lambda storage, chat_id: storage.set_user_status(chat_id, UserStatus.BLOCKED),
    ],
)
def test_nothing_is_sent_after_unwatching_or_blocking_during_the_round(bot, club, telegram, storage, caplog, interrupt):
    [first, second] = add_users(storage, UserStatus.ACTIVE, UserStatus.ACTIVE)
    follow(storage, first, seen=[])
    follow(storage, second, seen=[])
    club.answers[DAY] = [MORNING]
    telegram.on_send = lambda: interrupt(storage, second)  # пока уведомление уходит первому

    assert run_round(bot, telegram) == [(first, news(MORNING))]
    assert storage.watchers(Venue.SPARTAK, DAY) == [Watcher(first, keys(MORNING))]
    assert errors_in(caplog) == []


def test_watch_removed_while_its_notification_is_being_sent_does_not_return(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[])
    club.answers[DAY] = [MORNING]
    telegram.on_send = lambda: storage.unwatch(OWNER, DAY)

    run_round(bot, telegram)

    assert storage.watches(OWNER) == {}


def test_watches_of_a_chat_without_access_are_removed_without_sending(bot, club, telegram, storage, caplog):
    stranger = 333  # не владелец и не в users — например, прежний владелец
    follow(storage, stranger, seen=[])
    follow(storage, stranger, seen=[], day=NEXT_DAY)
    club.answers[DAY] = [MORNING]

    assert run_round(bot, telegram) == []
    assert storage.watches(stranger) == {}
    assert errors_in(caplog) == []


def test_two_watchers_cost_one_request_and_each_gets_own_news(bot, club, telegram, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    follow(storage, OWNER, seen=[MORNING])
    follow(storage, user, seen=[NOON])
    club.answers[DAY] = [MORNING, NOON]

    assert sorted(run_round(bot, telegram)) == [(OWNER, news(NOON)), (user, news(MORNING))]
    assert club.days == [DAY]


def test_failed_delivery_to_one_watcher_does_not_affect_the_other(bot, club, telegram, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    follow(storage, OWNER, seen=[])
    follow(storage, user, seen=[])
    club.answers[DAY] = [MORNING]
    telegram.errors[OWNER] = [TimedOut()]

    assert run_round(bot, telegram) == [(user, news(MORNING))]
    assert run_round(bot, telegram) == [(OWNER, news(MORNING))]


def test_unexpected_error_on_one_day_does_not_stop_the_round(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=[MORNING])
    follow(storage, OWNER, seen=[], day=NEXT_DAY)
    failure = KeyError('data')
    club.answers = {DAY: failure, NEXT_DAY: [slot(HARD, 'Корт №1', 9, day=NEXT_DAY)]}

    assert run_round(bot, telegram) == [(OWNER, news(*club.answers[NEXT_DAY], day=NEXT_DAY))]
    assert seen_by(storage, OWNER) == keys(MORNING)
    [error] = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert error.levelname == 'ERROR' and error.exc_info[1] is failure


def test_unexpected_error_while_sending_does_not_stop_the_round(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=[])
    follow(storage, OWNER, seen=[], day=NEXT_DAY)
    club.answers = {DAY: [MORNING], NEXT_DAY: [slot(HARD, 'Корт №1', 9, day=NEXT_DAY)]}
    failure = RuntimeError('сломалось при отправке')
    telegram.errors[OWNER] = [failure]

    assert run_round(bot, telegram) == [(OWNER, news(*club.answers[NEXT_DAY], day=NEXT_DAY))]
    assert seen_by(storage, OWNER) == frozenset()
    [error] = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert error.levelname == 'ERROR' and error.exc_info[1] is failure


def test_past_days_are_removed_without_requests(bot, club, telegram, storage):
    yesterday = NOW.date() - timedelta(days=1)
    follow(storage, OWNER, seen=[], day=yesterday)
    follow(storage, OWNER, seen=[], day=NOW.date())

    run_round(bot, telegram)

    assert club.days == [NOW.date()]
    assert list(storage.watches(OWNER)) == [NOW.date()]


def test_day_that_passed_while_waiting_for_the_api_is_removed(bot, club, telegram, storage, caplog):
    follow(storage, OWNER, seen=[MORNING])
    follow(storage, OWNER, seen=[], day=NEXT_DAY)
    club.answers[DAY] = DayPassed(DAY)

    assert run_round(bot, telegram) == []
    assert list(storage.watches(OWNER)) == [NEXT_DAY]
    assert errors_in(caplog) == []


def test_restart_compares_with_what_was_known_before_it(make_bot, club, telegram, storage, db_path):
    follow(storage, OWNER, seen=None)
    club.answers[DAY] = [MORNING]
    run_round(make_bot(club), telegram)

    reopened = Storage(db_path)
    restarted = CourtsBot(club, FakeService(), reopened, OWNER, now=club.now)
    try:
        club.answers[DAY] = [MORNING, NOON]  # слот освободился, пока бот стоял
        assert run_round(restarted, telegram) == [(OWNER, news(NOON))]
    finally:
        reopened.close()


def test_round_checks_only_its_own_club(make_bot, club, telegram, storage):
    lunda = Club()
    bot = make_bot(club, lunda)
    storage.watch(OWNER, DAY, list(Venue), limit=3)
    storage.save_seen(OWNER, Venue.LUNDA, DAY, [])
    court = slot(STADIUM, 'Крытые парные корты', 8, 2500)
    lunda.answers[DAY] = [court]

    assert run_round(bot, telegram, Venue.LUNDA) == [(OWNER, format_new_slots(Venue.LUNDA, DAY, [court]))]
    assert club.days == []
    assert seen_by(storage, OWNER) is None  # «Спартак» — своим кругом


def test_remember_fills_only_new_watchers_and_sends_nothing(bot, club, telegram, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    follow(storage, OWNER, seen=[MORNING])
    follow(storage, user, seen=None)
    club.answers[DAY] = [MORNING, NOON]

    asyncio.run(bot.day_watch.remember(OWNER, Venue.SPARTAK, DAY))

    assert club.days == [DAY]
    assert seen_by(storage, user) == keys(MORNING, NOON)
    assert seen_by(storage, OWNER) == keys(MORNING)  # о новом слоте ему ещё не писали
    assert run_round(bot, telegram) == [(OWNER, news(NOON))]


@pytest.mark.parametrize('failure', [ApiError('1С недоступна'), KeyError('data')])
def test_failed_remember_leaves_it_to_the_round(bot, club, telegram, storage, failure):
    follow(storage, OWNER, seen=None)
    club.answers[DAY] = failure

    asyncio.run(bot.day_watch.remember(OWNER, Venue.SPARTAK, DAY))

    assert seen_by(storage, OWNER) is None


def test_round_writes_one_info_line_without_chat_ids(bot, club, telegram, storage, caplog):
    caplog.set_level(logging.INFO)
    [user] = add_users(storage, UserStatus.ACTIVE)
    follow(storage, user, seen=[])
    follow(storage, user, seen=[], day=NEXT_DAY)
    club.answers[DAY] = [MORNING]

    run_round(bot, telegram)

    [record] = [record for record in caplog.records if record.name.startswith('tennis_booking')]
    assert record.levelname == 'INFO'
    assert record.getMessage().startswith('Слежение spartak: дат 2, уведомлений отправлено 1, за ')


def resubscribe(storage: Storage, chat_id: int) -> None:
    """«Не следить», а потом снова «Следить»: новое слежение, `seen` которого ещё не запомнили."""
    storage.unwatch(chat_id, DAY)
    storage.watch(chat_id, DAY, [Venue.SPARTAK], limit=3)


def test_watch_set_again_during_the_round_starts_silently(bot, club, telegram, storage, caplog):
    [first, second] = add_users(storage, UserStatus.ACTIVE, UserStatus.ACTIVE)
    follow(storage, first, seen=[])
    follow(storage, second, seen=[])
    club.answers[DAY] = [MORNING]
    telegram.on_send = lambda: resubscribe(storage, second)  # пока уведомление уходит первому

    assert run_round(bot, telegram) == [(first, news(MORNING))]
    assert errors_in(caplog) == []

    assert run_round(bot, telegram) == []  # первое запоминание — тоже без сообщения
    assert seen_by(storage, second) == keys(MORNING)


def test_round_does_not_replace_what_a_watch_set_again_has_already_remembered(bot, club, telegram, storage):
    [first, second] = add_users(storage, UserStatus.ACTIVE, UserStatus.ACTIVE)
    follow(storage, first, seen=[])
    follow(storage, second, seen=[])
    club.answers[DAY] = [MORNING, NOON]

    def resubscribe_and_remember() -> None:  # проверка после подписки увидела то, чего круг ещё не знает
        resubscribe(storage, second)
        storage.save_seen(second, Venue.SPARTAK, DAY, keys(MORNING, EVENING))

    telegram.on_send = resubscribe_and_remember

    assert run_round(bot, telegram) == [(first, news(MORNING, NOON))]
    assert seen_by(storage, second) == keys(MORNING, EVENING)


@pytest.mark.parametrize('remembered', [True, False])  # успела ли проверка после подписки до конца отправки
def test_watch_set_again_while_its_own_notification_is_being_sent_starts_silently(
    bot, club, telegram, storage, caplog, remembered
):
    follow(storage, OWNER, seen=[])
    club.answers[DAY] = [MORNING]
    deliver = telegram.send_message

    async def send_slowly(*args: object, **options: object) -> None:
        club.answers[DAY] = [MORNING, NOON]  # NOON освободился до новой подписки: человек видит его в ответе
        resubscribe(storage, OWNER)
        if remembered:
            await bot.day_watch.remember(OWNER, Venue.SPARTAK, DAY)
        await deliver(*args, **options)

    telegram.send_message = send_slowly
    assert run_round(bot, telegram) == [(OWNER, news(MORNING))]
    assert seen_by(storage, OWNER) == (keys(MORNING, NOON) if remembered else None)
    telegram.send_message = deliver

    assert run_round(bot, telegram) == []  # новых кортов нет
    assert seen_by(storage, OWNER) == keys(MORNING, NOON)
    assert errors_in(caplog) == []


def test_watch_keyboard_carries_the_club_and_the_day():
    [[button]] = watch_keyboard(Venue.LUNDA, DAY).inline_keyboard
    assert (button.text, button.callback_data) == ('Следить за кортами на эту дату', 'watch:lunda:2026-12-12')
    [[button]] = watch_keyboard(None, DAY).inline_keyboard
    assert button.callback_data == 'watch:any:2026-12-12'


def press_watch(bot: CourtsBot, chat_id: int = OWNER, club: str = 'any', day: date = DAY) -> Press:
    return press(bot.day_watch.watch_button, chat_id, f'watch:{club}:{day.isoformat()}')


def test_watch_button_of_any_club_watches_both_and_remembers_silently(make_bot, storage):
    spartak, lunda = Club(), Club()
    spartak.answers[DAY] = [MORNING]
    lunda.answers[DAY] = NotOpenYet(date(2026, 12, 11))

    pressed = press_watch(make_bot(spartak, lunda))

    assert pressed.texts == [format_watch_added(DAY, [Venue.SPARTAK, Venue.LUNDA])]  # о слотах — ни слова
    assert pressed.answered == 1
    assert storage.watches(OWNER) == {DAY: [Venue.SPARTAK, Venue.LUNDA]}
    assert spartak.days == lunda.days == [DAY]
    assert storage.watchers(Venue.SPARTAK, DAY) == [Watcher(OWNER, keys(MORNING))]
    assert storage.watchers(Venue.LUNDA, DAY) == [Watcher(OWNER, frozenset())]


@pytest.mark.parametrize('venue', list(Venue))
def test_watch_button_of_one_club_watches_only_it(make_bot, storage, venue):
    clubs = {Venue.SPARTAK: Club(), Venue.LUNDA: Club()}

    pressed = press_watch(make_bot(clubs[Venue.SPARTAK], clubs[Venue.LUNDA]), club=venue)

    assert pressed.texts == [format_watch_added(DAY, [venue])]
    assert storage.watches(OWNER) == {DAY: [venue]}
    assert {other: club.days for other, club in clubs.items()} == {
        other: [DAY] if other is venue else [] for other in Venue
    }


def test_watch_is_confirmed_before_the_club_is_asked(bot, club, storage):
    pressed = Press(OWNER, 'watch:spartak:2026-12-12')
    texts_at_request = []

    def slots_on(day: date) -> list[Slot]:
        texts_at_request.append(list(pressed.texts))
        return []

    club.slots_on = slots_on
    update = SimpleNamespace(effective_chat=pressed.chat, effective_message=None, callback_query=pressed.query)
    asyncio.run(bot.day_watch.watch_button(update, SimpleNamespace(bot=pressed.bot)))

    assert texts_at_request == [[format_watch_added(DAY, [Venue.SPARTAK])]]


def test_failed_check_after_watching_is_logged_and_left_to_the_round(bot, club, telegram, storage, caplog):
    club.answers[DAY] = ApiError('1С недоступна')

    pressed = press_watch(bot, club='spartak')

    assert pressed.texts == [format_watch_added(DAY, [Venue.SPARTAK])]
    assert seen_by(storage, OWNER) is None
    [warning] = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert '1С недоступна' in warning.getMessage()

    club.answers[DAY] = [MORNING]
    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER) == keys(MORNING)


def test_second_press_says_the_day_is_already_watched(bot, club, storage):
    press_watch(bot, club='spartak')

    pressed = press_watch(bot, club='spartak')

    assert pressed.texts == [format_already_watching(DAY)]
    assert club.days == [DAY]  # вторая проверка не нужна
    assert storage.watches(OWNER) == {DAY: [Venue.SPARTAK]}


def test_adding_a_club_to_a_watched_day_checks_only_the_new_one(make_bot, storage):
    spartak, lunda = Club(), Club()
    bot = make_bot(spartak, lunda)
    press_watch(bot, club='lunda')

    pressed = press_watch(bot, club='any')

    assert pressed.texts == [format_watch_added(DAY, [Venue.SPARTAK, Venue.LUNDA])]
    assert (spartak.days, lunda.days) == ([DAY], [DAY])


def test_fourth_day_is_refused_even_for_the_owner(bot, club, storage):
    days = [DAY + timedelta(days=n) for n in range(4)]
    for day in days[:3]:
        assert press_watch(bot, day=day).texts == [format_watch_added(day, list(Venue))]  # два клуба — одна дата

    pressed = press_watch(bot, day=days[3])

    assert pressed.texts == [format_watch_limit(3)]
    assert list(storage.watches(OWNER)) == days[:3]
    assert club.days == days[:3]


def test_yesterday_does_not_take_a_place_after_midnight(bot, storage):
    yesterday = NOW.date() - timedelta(days=1)  # круг после полуночи ещё не прошёл
    for day in [yesterday, DAY, NEXT_DAY]:
        follow(storage, OWNER, seen=[], day=day)

    press_watch(bot, club='spartak', day=NOW.date())

    assert list(storage.watches(OWNER)) == [NOW.date(), DAY, NEXT_DAY]


def test_watch_button_of_a_passed_day_is_refused(bot, club, storage):
    pressed = press_watch(bot, day=NOW.date() - timedelta(days=1))

    assert pressed.texts == ['06.12.2026 уже прошло']
    assert storage.watches(OWNER) == {}
    assert club.days == []


def test_watch_button_of_a_blocked_user_is_refused(bot, club, storage):
    [user] = add_users(storage, UserStatus.BLOCKED)

    pressed = press_watch(bot, user)

    assert pressed.texts == [DENIED]
    assert storage.watches(user) == {}
    assert club.days == []


def test_user_blocked_while_the_press_is_handled_gets_no_watch(bot, club, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    pressed = Press(user, 'watch:any:2026-12-12')

    async def block(text: str | None = None) -> None:  # владелец нажал «Заблокировать», пока снимались «часики»
        storage.set_user_status(user, UserStatus.BLOCKED)

    pressed.query.answer = block
    update = SimpleNamespace(effective_chat=pressed.chat, effective_message=None, callback_query=pressed.query)
    asyncio.run(bot.day_watch.watch_button(update, SimpleNamespace(bot=pressed.bot)))

    assert pressed.texts == [DENIED]
    assert storage.watches(user) == {}
    assert club.days == []


def test_unwatch_keyboard_has_a_button_per_day():
    buttons = [
        [(button.text, button.callback_data) for button in row]
        for row in unwatch_keyboard([DAY, date(2027, 1, 5)]).inline_keyboard
    ]
    assert buttons == [
        [('Не следить за 12.12', 'unwatch:2026-12-12')],
        [('Не следить за 05.01', 'unwatch:2027-01-05')],
    ]


def press_unwatch(bot: CourtsBot, chat_id: int = OWNER, day: date = DAY) -> Press:
    return press(bot.day_watch.unwatch_button, chat_id, f'unwatch:{day.isoformat()}')


def test_confirmation_and_already_watching_have_the_unwatch_button(bot):
    assert press_watch(bot).markups == [unwatch_keyboard([DAY])]
    assert press_watch(bot).markups == [unwatch_keyboard([DAY])]  # «Уже слежу»


def test_refusals_to_watch_have_no_unwatch_button(bot):
    for n in range(3):
        press_watch(bot, day=DAY + timedelta(days=n))

    assert press_watch(bot, day=DAY + timedelta(days=3)).markups == [None]  # лимит
    assert press_watch(bot, day=NOW.date() - timedelta(days=1)).markups == [None]  # дата прошла


def test_notification_has_the_unwatch_button(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[])
    club.answers[DAY] = [MORNING]

    run_round(bot, telegram)

    assert [options['reply_markup'] for options in telegram.options] == [unwatch_keyboard([DAY])]


def test_long_notification_has_the_unwatch_button_only_under_the_last_part(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[])
    club.answers[DAY] = [
        slot(HARD, f'Корт №{n} с длинным названием', hour) for hour in range(7, 23) for n in range(1, 11)
    ]

    run_round(bot, telegram)

    markups = [options['reply_markup'] for options in telegram.options]
    assert len(markups) > 1
    assert markups == [None] * (len(markups) - 1) + [unwatch_keyboard([DAY])]


def test_unwatch_button_removes_the_day_in_all_clubs_and_only_it(bot, club, storage):
    [other] = add_users(storage, UserStatus.ACTIVE)
    for chat_id in (OWNER, other):
        for day in (DAY, NEXT_DAY):
            storage.watch(chat_id, day, list(Venue), limit=3)

    pressed = press_unwatch(bot)

    assert pressed.texts == ['Больше не слежу за 12.12.']
    assert pressed.answered == 1
    assert storage.watches(OWNER) == {NEXT_DAY: list(Venue)}
    assert storage.watches(other) == {DAY: list(Venue), NEXT_DAY: list(Venue)}
    assert club.days == []


def test_second_unwatch_press_says_the_day_is_not_watched(bot, storage):
    follow(storage, OWNER, seen=[])
    press_unwatch(bot)

    pressed = press_unwatch(bot)

    assert pressed.texts == ['Уже не слежу за 12.12.']
    assert pressed.answered == 1


def test_unwatch_button_of_a_blocked_user_is_refused(bot, storage):
    [user] = add_users(storage, UserStatus.BLOCKED)

    assert press_unwatch(bot, user).texts == [DENIED]


def test_nothing_is_sent_after_the_unwatch_button(bot, club, telegram, storage):
    follow(storage, OWNER, seen=[])
    club.answers[DAY] = [MORNING]

    press_unwatch(bot)

    assert run_round(bot, telegram) == []
    assert club.days == []  # за датой больше никто не следит — клуб не спрашиваем


class HeldClub(Club):
    """Клуб, который не отвечает, пока не вызван `release.set()`; `asked` — первый запрос дошёл."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = threading.Event()
        self.release = threading.Event()

    def slots_on(self, day: date) -> list[Slot]:
        self.asked.set()
        assert self.release.wait(timeout=5)
        return super().slots_on(day)


def start_press(handler, data: str, chat_id: int = OWNER) -> asyncio.Task:
    """Нажатие в уже идущем event loop: можно нажать ещё раз, пока прошлое не обработано."""
    pressed = Press(chat_id, data)
    update = SimpleNamespace(effective_chat=pressed.chat, effective_message=None, callback_query=pressed.query)
    return asyncio.create_task(handler(update, SimpleNamespace(bot=pressed.bot)))


def test_watching_again_during_the_check_does_not_queue_another_one(make_bot, storage):
    club = HeldClub()
    club.answers[DAY] = [MORNING]
    bot = make_bot(club)

    async def around() -> None:
        first = start_press(bot.day_watch.watch_button, 'watch:spartak:2026-12-12')
        assert await asyncio.to_thread(club.asked.wait, 5)
        again = []
        for _ in range(3):
            await start_press(bot.day_watch.unwatch_button, 'unwatch:2026-12-12')
            assert storage.watches(OWNER) == {}
            again.append(start_press(bot.day_watch.watch_button, 'watch:spartak:2026-12-12'))
            await asyncio.wait(again, timeout=0.2)  # лишняя проверка встала бы здесь в очередь
        club.release.set()
        await asyncio.gather(first, *again)

    asyncio.run(around())

    assert club.days == [DAY]
    assert seen_by(storage, OWNER) == keys(MORNING)  # запомнила первая проверка


def test_check_in_progress_does_not_hold_other_days_and_clubs(make_bot, storage):
    spartak, lunda = HeldClub(), Club()
    bot = make_bot(spartak, lunda)

    async def together() -> None:
        first = start_press(bot.day_watch.watch_button, 'watch:spartak:2026-12-12')
        assert await asyncio.to_thread(spartak.asked.wait, 5)
        others = [
            start_press(bot.day_watch.watch_button, 'watch:lunda:2026-12-12'),
            start_press(bot.day_watch.watch_button, 'watch:spartak:2026-12-13'),
        ]
        await asyncio.wait(others, timeout=0.2)
        spartak.release.set()
        await asyncio.gather(first, *others)

    asyncio.run(together())

    assert (spartak.days, lunda.days) == ([DAY, NEXT_DAY], [DAY])


def test_watching_again_after_the_check_remembers_anew(bot, club, storage):
    press_watch(bot, club='spartak')
    press_unwatch(bot)
    club.answers[DAY] = [MORNING]

    press_watch(bot, club='spartak')

    assert club.days == [DAY, DAY]
    assert seen_by(storage, OWNER) == keys(MORNING)


@pytest.mark.parametrize('answer', [[], NotOpenYet(DAY)])  # NotOpenYet — даты за окном записи
def test_one_chat_cannot_fill_the_queue_with_different_days(make_bot, storage, answer):
    [other] = add_users(storage, UserStatus.ACTIVE)
    lunda = HeldClub()
    days = [DAY + timedelta(days=n) for n in range(20)]
    others_day = days[-1] + timedelta(days=1)
    lunda.answers = dict.fromkeys(days, answer) | {others_day: [MORNING]}
    bot = make_bot(Club(), lunda)

    async def cycle() -> None:
        presses = []
        for day in days:
            presses.append(start_press(bot.day_watch.watch_button, f'watch:lunda:{day}'))
            await asyncio.sleep(0)
            await start_press(bot.day_watch.unwatch_button, f'unwatch:{day}')
        presses.append(start_press(bot.day_watch.watch_button, f'watch:lunda:{others_day}', other))
        await asyncio.wait(presses, timeout=0.2)
        lunda.release.set()
        await asyncio.gather(*presses)

    asyncio.run(cycle())

    assert lunda.days == [*days[:WATCHED_DAYS_LIMIT], others_day]
    assert storage.watchers(Venue.LUNDA, others_day) == [Watcher(other, keys(MORNING))]  # у другого — как обычно


def test_limit_of_checks_counts_days_and_is_not_bypassed_by_the_other_club(make_bot, storage):
    spartak, lunda = HeldClub(), HeldClub()
    bot = make_bot(spartak, lunda)
    days = [DAY + timedelta(days=n) for n in range(5)]

    async def cycle() -> None:
        presses = []
        for club, day in [
            *(('lunda', day) for day in days[:3]),
            ('spartak', days[3]),  # новая дата в другом клубе
            ('any', days[4]),
            ('lunda', days[0]),  # повтор даты, которую уже проверяют
            ('any', days[0]),  # второй клуб той же даты — не новая дата
        ]:
            presses.append(start_press(bot.day_watch.watch_button, f'watch:{club}:{day}'))
            await asyncio.wait(presses, timeout=0.05)
            await start_press(bot.day_watch.unwatch_button, f'unwatch:{day}')
        spartak.release.set()
        lunda.release.set()
        await asyncio.gather(*presses)

    asyncio.run(cycle())

    assert lunda.days == days[:3]
    assert spartak.days == [days[0]]


def test_watch_over_the_limit_of_checks_is_remembered_by_the_round(make_bot, telegram, storage):
    club = HeldClub()
    bot = make_bot(club)
    days = [DAY + timedelta(days=n) for n in range(4)]
    club.answers[days[3]] = [slot(HARD, 'Корт №1', 9, day=days[3])]

    async def presses() -> None:
        started = [start_press(bot.day_watch.watch_button, f'watch:spartak:{day}') for day in days[:3]]
        await asyncio.wait(started, timeout=0.05)
        await start_press(bot.day_watch.unwatch_button, f'unwatch:{days[0]}')
        started.append(start_press(bot.day_watch.watch_button, f'watch:spartak:{days[3]}'))
        await asyncio.wait(started, timeout=0.05)
        club.release.set()
        await asyncio.gather(*started)

    asyncio.run(presses())
    assert list(storage.watches(OWNER)) == days[1:]
    assert seen_by(storage, OWNER, days[3]) is None

    assert run_round(bot, telegram) == []
    assert seen_by(storage, OWNER, days[3]) == keys(*club.answers[days[3]])


def test_finished_checks_free_the_limit(bot, club):
    days = [DAY + timedelta(days=n) for n in range(5)]
    for day in days:
        press_watch(bot, club='spartak', day=day)
        press_unwatch(bot, day=day)

    assert club.days == days
