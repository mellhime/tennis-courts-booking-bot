import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from telegram.error import Forbidden, TimedOut

from tennis_booking.bot.app import CourtsBot
from tennis_booking.bot.day_watch import slot_key
from tennis_booking.bot_messages import TELEGRAM_LIMIT, format_new_slots
from tennis_booking.models import Slot, Venue
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet
from tennis_booking.storage import Storage, UserStatus, Watcher
from tests.bot.helpers import DAY, HARD, NOW, OWNER, STADIUM, FakeService, add_users, slot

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

    asyncio.run(bot.day_watch.remember(Venue.SPARTAK, DAY))

    assert club.days == [DAY]
    assert seen_by(storage, user) == keys(MORNING, NOON)
    assert seen_by(storage, OWNER) == keys(MORNING)  # о новом слоте ему ещё не писали
    assert run_round(bot, telegram) == [(OWNER, news(NOON))]


@pytest.mark.parametrize('failure', [ApiError('1С недоступна'), KeyError('data')])
def test_failed_remember_leaves_it_to_the_round(bot, club, telegram, storage, failure):
    follow(storage, OWNER, seen=None)
    club.answers[DAY] = failure

    asyncio.run(bot.day_watch.remember(Venue.SPARTAK, DAY))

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
