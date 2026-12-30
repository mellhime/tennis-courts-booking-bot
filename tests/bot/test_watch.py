import asyncio
from datetime import date

import pytest
from telegram.error import Forbidden, TimedOut

from tennis_booking.bot.day_watch import unwatch_keyboard
from tennis_booking.bot.watch import WATCH_INTERVAL, month_to_watch
from tennis_booking.bot_messages import (
    ClubWatch,
    WatchAttempt,
    format_checks_failing,
    format_checks_recovered,
    format_lunda_open,
    format_month_open,
    format_status,
)
from tennis_booking.models import MonthCheck, Venue
from tennis_booking.sources import ApiError
from tennis_booking.storage import UserStatus
from tests.bot.helpers import (
    HARD,
    JANUARY,
    NOW,
    OWNER,
    USER,
    WATCH_DAY,
    Chat,
    FakeService,
    Recipients,
    add_users,
    request,
    run_job,
    send,
    slot,
)

JANUARY_SLOT = slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3))
LUNDA_CLOSED = date(2026, 12, 31)  # maxDate Lunda, пока январь не открыт


def spartak_status(notified_at, undelivered, last) -> str:
    """/status владельца с этим «Спартаком»; Lunda ещё не проверялась."""
    clubs = [ClubWatch(Venue.SPARTAK, notified_at, undelivered, last), ClubWatch(Venue.LUNDA, None, False, None)]
    return format_status(JANUARY, clubs, details=True)


def failed_spartak_status(ending: str) -> str:
    return (
        f'Запись на 01.2027:\nСпартак: проверяю раз в час, последняя проверка 20.12 09:00 не удалась{ending}\n'
        'Связист: проверяю раз в час, результата ещё нет.'
    )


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

    assert run_job(bot.watch.watch_next_month, data=Venue.SPARTAK) == []
    assert service.months == [JANUARY]
    assert storage.notified_at(Venue.SPARTAK, JANUARY) is None
    assert send(bot.watch.status, OWNER) == [
        spartak_status(None, False, WatchAttempt(at=WATCH_DAY, month=JANUARY, error=None))
    ]


def test_watch_notifies_once_when_month_opens(make_bot, storage):
    service = FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT)
    bot = make_bot(service)

    first = run_job(bot.watch.watch_next_month, data=Venue.SPARTAK)
    second = run_job(bot.watch.watch_next_month, data=Venue.SPARTAK)

    assert first == [format_month_open(MonthCheck(month=JANUARY, first_slot=JANUARY_SLOT))]
    assert second == []
    assert service.months == [JANUARY]  # после уведомления месяц больше не проверяем
    assert storage.notified_at(Venue.SPARTAK, JANUARY) == WATCH_DAY
    assert send(bot.watch.status, OWNER) == [spartak_status(WATCH_DAY, False, None)]


def test_unsent_notification_is_retried_without_checking_the_month_again(make_bot, storage):
    service = FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT)
    bot = make_bot(service)

    assert run_job(bot.watch.watch_next_month, failures=1, data=Venue.SPARTAK) == []

    assert storage.notified_at(Venue.SPARTAK, JANUARY) == WATCH_DAY
    assert send(bot.watch.status, OWNER) == [spartak_status(WATCH_DAY, True, None)]
    assert run_job(bot.watch.watch_next_month, data=Venue.SPARTAK) == [
        format_month_open(MonthCheck(month=JANUARY, first_slot=JANUARY_SLOT))
    ]
    assert service.months == [JANUARY]  # повтор — из очереди, без запроса к API
    assert storage.undelivered(Venue.SPARTAK, JANUARY) == []


def test_failed_recipient_does_not_block_the_others_and_gets_only_a_retry(make_bot, storage):
    service = FakeService(now=WATCH_DAY)
    bot = make_bot(service)
    storage.mark_notified(Venue.SPARTAK, JANUARY, WATCH_DAY, 'Открылась запись на 01.2027.', [OWNER, USER])
    recipients = Recipients(errors={OWNER: [TimedOut()]})  # первому в очереди отправка падает один раз

    asyncio.run(bot.watch.watch_next_month(recipients.context))
    assert recipients.received == [USER]
    assert [delivery.chat_id for delivery in storage.undelivered(Venue.SPARTAK, JANUARY)] == [OWNER]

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
    assert storage.undelivered(Venue.SPARTAK, JANUARY) == []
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
    storage.add_user(USER, 'Аня', NOW)
    bot = make_bot(FakeService(now=WATCH_DAY, error=ValueError('Expecting value: line 1 column 1 (char 0)')))

    with pytest.raises(ValueError):  # в лог с трейсбеком — через on_error
        run_job(bot.watch.watch_next_month, data=Venue.SPARTAK)

    assert storage.notified_at(Venue.SPARTAK, JANUARY) is None
    assert send(bot.watch.status, OWNER) == [failed_spartak_status(': Expecting value: line 1 column 1 (char 0)')]
    assert send(bot.watch.status, USER) == [failed_spartak_status('.')]


@pytest.mark.parametrize(
    ('error', 'details', 'logged'),
    [
        (
            ApiError('1C: Сервер временно не доступен'),
            '1C: Сервер временно не доступен',
            'ApiError: 1C: Сервер временно не доступен',
        ),
        (TimeoutError(), 'TimeoutError', 'TimeoutError: '),  # без текста
        (ApiError('я' * 5000), 'я' * 200 + '…', 'ApiError: ' + 'я' * 5000),  # в сообщение Telegram не влезло бы
    ],
)
def test_watch_api_error_is_not_a_notification(make_bot, storage, caplog, error, details, logged):
    storage.add_user(USER, 'Аня', NOW)
    bot = make_bot(FakeService(now=WATCH_DAY, error=error))

    assert run_job(bot.watch.watch_next_month, data=Venue.SPARTAK) == []
    assert storage.notified_at(Venue.SPARTAK, JANUARY) is None
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert warning.getMessage().startswith('Проверка 2027-01 spartak: ошибка за ')
    assert warning.getMessage().endswith(f' с: {logged}')
    assert send(bot.watch.status, OWNER) == [failed_spartak_status(f': {details}')]
    assert send(bot.watch.status, USER) == [failed_spartak_status('.')]


def lunda_status(notified_at, last) -> str:
    """/status владельца с этой Lunda; «Спартак» ещё не проверялся."""
    clubs = [ClubWatch(Venue.SPARTAK, None, False, None), ClubWatch(Venue.LUNDA, notified_at, False, last)]
    return format_status(JANUARY, clubs, details=True)


def test_lunda_closed_while_its_last_day_is_in_this_month(make_bot, storage):
    bot = make_bot(FakeService(now=WATCH_DAY), lunda=FakeService(last=LUNDA_CLOSED))

    assert run_job(bot.watch.watch_next_month, data=Venue.LUNDA) == []
    assert storage.notified_at(Venue.LUNDA, JANUARY) is None
    assert send(bot.watch.status, OWNER) == [lunda_status(None, WatchAttempt(at=WATCH_DAY, month=JANUARY, error=None))]


def test_lunda_notifies_once_when_its_last_day_moves_into_next_month(make_bot, storage):
    service = FakeService(now=WATCH_DAY)
    bot = make_bot(service, lunda=FakeService(last=date(2027, 1, 31)))

    first = run_job(bot.watch.watch_next_month, data=Venue.LUNDA)
    second = run_job(bot.watch.watch_next_month, data=Venue.LUNDA)

    assert first == [format_lunda_open(JANUARY, date(2027, 1, 31))]
    assert second == []
    assert service.months == []  # «Спартак» — своей задачей
    assert storage.notified_at(Venue.LUNDA, JANUARY) == WATCH_DAY
    assert storage.notified_at(Venue.SPARTAK, JANUARY) is None
    assert send(bot.watch.status, OWNER) == [lunda_status(WATCH_DAY, None)]


def test_lunda_api_error_is_not_a_notification(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)
    bot = make_bot(FakeService(now=WATCH_DAY), lunda=FakeService(error=ApiError('«Связист» ответил HTTP 502')))

    assert run_job(bot.watch.watch_next_month, data=Venue.LUNDA) == []
    assert storage.notified_at(Venue.LUNDA, JANUARY) is None
    failed = (
        'Запись на 01.2027:\nСпартак: проверяю раз в час, результата ещё нет.\n'
        'Связист: проверяю раз в час, последняя проверка 20.12 09:00 не удалась'
    )
    assert send(bot.watch.status, OWNER) == [f'{failed}: «Связист» ответил HTTP 502']
    assert send(bot.watch.status, USER) == [f'{failed}.']


@pytest.mark.parametrize(
    ('venue', 'data'), [(Venue.SPARTAK, 'pick:spartak:2027-01'), (Venue.LUNDA, 'pick:lunda:2027-01')]
)
def test_notification_has_a_button_to_pick_a_date_of_its_club_and_month(make_bot, storage, venue, data):
    storage.add_user(USER, 'Аня', NOW)
    service = FakeService(now=WATCH_DAY, first_slot=JANUARY_SLOT)
    bot = make_bot(service, lunda=FakeService(last=date(2027, 1, 31)))
    recipients = Recipients(errors={OWNER: [TimedOut()]}, venue=venue)

    asyncio.run(bot.watch.watch_next_month(recipients.context))
    asyncio.run(bot.watch.watch_next_month(recipients.context))  # повтор владельцу — тоже с кнопкой

    assert recipients.received == [USER, OWNER]
    for markup in recipients.markups:
        [[button]] = markup.inline_keyboard
        assert (button.text, button.callback_data) == ('Выбрать дату', data)


DOWN = ApiError('1C: Сервер временно не доступен')


def hourly_check(bot, clock, venue=Venue.SPARTAK, failures=0) -> list[str]:
    """Проверка клуба и час до следующей; тексты владельцу. `clock` — сервис, по времени которого живёт бот."""
    texts = run_job(bot.watch.watch_next_month, failures=failures, data=venue)
    clock.current += WATCH_INTERVAL
    return texts


def failing(count: int, venue=Venue.SPARTAK, since=WATCH_DAY, error: str = str(DOWN)) -> list[str]:
    return [format_checks_failing(venue, since, count, error)]


def test_owner_is_told_once_after_three_failed_checks_in_a_row(make_bot, storage):
    storage.add_user(USER, 'Аня', NOW)  # Chat в run_job принимает сообщения только владельцу
    service = FakeService(now=WATCH_DAY, error=DOWN)
    bot = make_bot(service)

    assert [hourly_check(bot, service) for _ in range(5)] == [[], [], failing(3), [], []]


def test_owner_is_told_once_when_checks_pass_again(make_bot):
    service = FakeService(now=WATCH_DAY, error=DOWN)
    bot = make_bot(service)
    for _ in range(3):
        hourly_check(bot, service)

    service.error = None

    recovered = [format_checks_recovered(Venue.SPARTAK)]
    assert [hourly_check(bot, service) for _ in range(2)] == [recovered, []]


def test_success_without_a_report_is_silent_and_resets_the_count(make_bot):
    service = FakeService(now=WATCH_DAY, error=DOWN)
    bot = make_bot(service)
    hourly_check(bot, service)
    hourly_check(bot, service)

    service.error = None
    assert hourly_check(bot, service) == []

    service.error = DOWN
    since = WATCH_DAY + 3 * WATCH_INTERVAL
    assert [hourly_check(bot, service) for _ in range(3)] == [[], [], failing(3, since=since)]


@pytest.mark.parametrize('failures', [0, 1])  # 1 — сообщение о восстановлении не ушло
def test_recovery_with_an_open_month_still_sends_the_notification(make_bot, failures):
    service = FakeService(now=WATCH_DAY, error=DOWN, first_slot=JANUARY_SLOT)
    bot = make_bot(service)
    for _ in range(3):
        hourly_check(bot, service)

    service.error = None
    texts = hourly_check(bot, service, failures=failures)

    opened = format_month_open(MonthCheck(month=JANUARY, first_slot=JANUARY_SLOT))
    assert texts == [format_checks_recovered(Venue.SPARTAK), opened][failures:]


def test_unsent_report_is_retried_on_the_next_failed_check(make_bot, caplog):
    service = FakeService(now=WATCH_DAY, error=DOWN)
    bot = make_bot(service)
    hourly_check(bot, service)
    hourly_check(bot, service)

    assert hourly_check(bot, service, failures=1) == []
    assert caplog.records[-1].levelname == 'WARNING'
    assert caplog.records[-1].getMessage() == 'Сообщение владельцу о проверках spartak не ушло: Timed out'
    assert [hourly_check(bot, service) for _ in range(2)] == [failing(4), []]


def test_unsent_report_is_not_followed_by_a_recovery_message(make_bot):
    service = FakeService(now=WATCH_DAY, error=DOWN)
    bot = make_bot(service)
    for _ in range(3):
        hourly_check(bot, service, failures=1)

    service.error = None

    assert hourly_check(bot, service) == []


@pytest.mark.parametrize('failures', [0, 1])  # 1 — сбой отправки не подменяет исходное исключение
def test_unexpected_error_counts_as_a_failure_and_is_raised(make_bot, failures):
    service = FakeService(now=WATCH_DAY, error=ValueError('сломался разбор'))
    bot = make_bot(service)
    chat = Chat(OWNER, failures)
    context = Recipients().context
    context.bot = chat.bot

    for _ in range(3):
        with pytest.raises(ValueError, match='сломался разбор'):
            asyncio.run(bot.watch.watch_next_month(context))
        service.current += WATCH_INTERVAL

    assert chat.texts == failing(3, error='сломался разбор')[failures:]


def test_clubs_count_failures_separately(make_bot):
    spartak = FakeService(now=WATCH_DAY, error=DOWN)
    lunda = FakeService(last=LUNDA_CLOSED, error=ApiError('«Связист» ответил HTTP 502'))
    bot = make_bot(spartak, lunda=lunda)

    assert [run_job(bot.watch.watch_next_month, data=Venue.LUNDA) for _ in range(2)] == [[], []]
    assert [run_job(bot.watch.watch_next_month, data=Venue.SPARTAK) for _ in range(3)] == [[], [], failing(3)]
    lunda.error = None
    assert run_job(bot.watch.watch_next_month, data=Venue.LUNDA) == []  # «Спартак» всё ещё не отвечает
    spartak.error = None
    assert run_job(bot.watch.watch_next_month, data=Venue.SPARTAK) == [format_checks_recovered(Venue.SPARTAK)]


def test_open_month_is_not_checked_and_keeps_the_count(make_bot, storage):
    service = FakeService(now=WATCH_DAY, error=DOWN)
    bot = make_bot(service)
    hourly_check(bot, service)
    streak = bot.watch.failures[Venue.SPARTAK]
    storage.mark_notified(Venue.SPARTAK, JANUARY, WATCH_DAY, 'Открылась запись на 01.2027.', [])

    assert hourly_check(bot, service) == []
    assert service.months == [JANUARY]
    assert (bot.watch.failures, streak.count) == ({Venue.SPARTAK: streak}, 1)


def test_secret_is_masked_in_the_report_and_in_status(make_bot, monkeypatch):
    monkeypatch.setenv('API_KEY', 'fake-key-0123456789')
    service = FakeService(now=WATCH_DAY, error=ApiError('ключ fake-key-0123456789 не подошёл'))
    bot = make_bot(service)

    texts = [hourly_check(bot, service) for _ in range(3)]

    assert texts[-1] == failing(3, error='ключ *** не подошёл')
    [status] = send(bot.watch.status, OWNER)
    assert 'не удалась: ключ *** не подошёл\n' in status


def ask_status(bot, chat_id: int) -> Chat:
    chat, call = request(bot.watch.status, chat_id)
    asyncio.run(call)
    return chat


NOT_CHECKED = (
    'Запись на 01.2027:\n'
    'Спартак: проверяю раз в час, результата ещё нет.\n'
    'Связист: проверяю раз в час, результата ещё нет.'
)


def test_status_lists_own_watched_days_with_unwatch_buttons(make_bot, storage):
    [user, other] = add_users(storage, UserStatus.ACTIVE, UserStatus.ACTIVE)
    later, sooner = date(2027, 1, 15), date(2026, 12, 25)
    storage.watch(user, later, [Venue.LUNDA, Venue.SPARTAK], limit=3)
    storage.watch(user, sooner, [Venue.LUNDA], limit=3)
    storage.watch(other, date(2026, 12, 30), [Venue.SPARTAK], limit=3)
    bot = make_bot(FakeService(now=WATCH_DAY))

    chat = ask_status(bot, user)

    assert chat.texts == [f'{NOT_CHECKED}\n\nСлежу за датами:\n25.12 (пт) — Связист\n15.01 (пт) — Спартак, Связист']
    assert chat.markups == [unwatch_keyboard([sooner, later])]


def test_status_without_own_watches_has_no_block_and_no_buttons(make_bot, storage):
    [user] = add_users(storage, UserStatus.ACTIVE)
    storage.watch(user, date(2026, 12, 30), [Venue.SPARTAK], limit=3)
    bot = make_bot(FakeService(now=WATCH_DAY))

    chat = ask_status(bot, OWNER)  # чужие слежения не видит и владелец

    assert chat.texts == [NOT_CHECKED]
    assert chat.markups == [None]


def test_status_after_midnight_does_not_show_yesterday(make_bot, storage):
    for day in (date(2026, 12, 19), WATCH_DAY.date()):  # круг после полуночи ещё не прошёл
        storage.watch(OWNER, day, [Venue.SPARTAK], limit=3)
    bot = make_bot(FakeService(now=WATCH_DAY))

    chat = ask_status(bot, OWNER)

    assert chat.texts == [f'{NOT_CHECKED}\n\nСлежу за датами:\n20.12 (вс) — Спартак']
    assert chat.markups == [unwatch_keyboard([WATCH_DAY.date()])]
