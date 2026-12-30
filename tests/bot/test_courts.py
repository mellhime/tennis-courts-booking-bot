import asyncio
import json
import logging
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from telegram import Bot
from telegram.error import Forbidden, TimedOut
from telegram.request import HTTPXRequest

from tennis_booking.bot.day_watch import watch_keyboard
from tennis_booking.bot_messages import FAILED, VenueDay, format_day
from tennis_booking.models import Club, Venue
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet
from tennis_booking.sources.lunda.api import LundaApi
from tennis_booking.sources.lunda.source import LundaSource
from tennis_booking.storage import UserStatus
from tests.bot.helpers import (
    DAY,
    HARD,
    NOW,
    OWNER,
    STADIUM,
    USER,
    Chat,
    FakeService,
    SlowService,
    add_users,
    any_club_answer,
    press,
    request,
    run_job,
    send,
    slot,
)
from tests.sources.lunda.samples import SETTINGS

SPARTAK_FAILED = 'Спартак: не удалось получить расписание, попробуй позже.'


def test_courts_replies_with_free_slots_of_every_club(make_bot, storage, caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])
    lunda = FakeService(slots=[slot(STADIUM, 'Крытые парные корты', 8), slot(STADIUM, 'Крытые парные корты', 9)])

    replies = send(make_bot(service, lunda).day_checks.courts, OWNER, ['2026-12-12'])

    assert service.days == lunda.days == [DAY]
    assert replies == ['Проверяю 12.12 (сб), это до полуминуты…', any_club_answer(DAY, service.slots, lunda.slots)]
    assert storage.pending() == []
    assert sorted(r.getMessage().split(' за ')[0] for r in caplog.records) == [
        '/courts lunda 2026-12-12: 2 слотов',
        '/courts lunda 2026-12-12: проверяю',
        '/courts spartak 2026-12-12: 1 слотов',
        '/courts spartak 2026-12-12: проверяю',
    ]


@pytest.mark.parametrize('venue', list(Venue))
def test_courts_of_one_club_asks_only_it(make_bot, storage, venue):
    sources = {Venue.SPARTAK: FakeService(slots=[slot(HARD, 'Корт №1', 7)]), Venue.LUNDA: FakeService()}

    replies = send(
        make_bot(sources[Venue.SPARTAK], sources[Venue.LUNDA]).day_checks.courts, OWNER, [venue, '2026-12-12']
    )

    assert {other: source.days for other, source in sources.items()} == {
        other: [DAY] if other is venue else [] for other in Venue
    }
    assert replies[-1] == format_day(DAY, [VenueDay(venue, sources[venue].slots)])


def test_courts_answer_goes_to_telegram_as_html_without_link_preview(make_bot, storage):
    sent = []  # тела запросов sendMessage

    def telegram_api(request: httpx.Request) -> httpx.Response:
        sent.append(dict(httpx.QueryParams(request.content.decode())))
        message = {'message_id': 1, 'date': 0, 'chat': {'id': OWNER, 'type': 'private'}}
        return httpx.Response(200, json={'ok': True, 'result': message})

    bot = Bot('1:test', request=HTTPXRequest(httpx_kwargs={'transport': httpx.MockTransport(telegram_api)}))
    service = FakeService(slots=[slot(Club(id='hard', title='ХАРД <b>&'), 'Корт №1', 7)])
    check = storage.add_pending(OWNER, DAY, Venue.SPARTAK)

    asyncio.run(make_bot(service).day_checks._check_day(bot, check, 'Проверяю…'))

    [_, answer] = sent
    assert answer['text'] == format_day(DAY, [VenueDay(Venue.SPARTAK, service.slots)])
    assert 'ХАРД &lt;b&gt;&amp; · ' in answer['text']
    assert answer['parse_mode'] == 'HTML'
    assert json.loads(answer['link_preview_options']) == {'is_disabled': True}


def test_courts_explains_bad_date_without_calling_api(make_bot, storage):
    service = FakeService()

    replies = send(make_bot(service).day_checks.courts, OWNER, ['завтра'])

    assert service.days == []
    assert replies == ['Не понял дату «завтра». Формат: /courts 2026-12-12']
    assert storage.pending() == []


@pytest.mark.parametrize(
    ('error', 'logged'),
    [
        (ApiError('1C: Сервер временно не доступен'), 'ApiError: 1C: Сервер временно не доступен'),
        (TimeoutError(), 'TimeoutError: '),  # без текста
    ],
)
def test_courts_reports_api_error_of_one_club_next_to_the_other(make_bot, storage, caplog, error, logged):
    service = FakeService(error=error)
    lunda = FakeService(slots=[slot(STADIUM, 'Крытые парные корты', 8)])

    replies = send(make_bot(service, lunda).day_checks.courts, OWNER, ['2026-12-12'])

    assert replies[-1] == format_day(
        DAY, [VenueDay(Venue.SPARTAK, [], failed=True), VenueDay(Venue.LUNDA, lunda.slots)]
    )
    assert SPARTAK_FAILED in replies[-1].split('\n\n')
    assert storage.pending() == []
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert warning.getMessage().startswith('/courts spartak 2026-12-12: ошибка за ')
    assert warning.getMessage().endswith(f' с: {logged}')


def test_courts_says_until_when_a_club_is_open(make_bot):
    lunda = FakeService(error=NotOpenYet(date(2026, 12, 31)))

    replies = send(make_bot(FakeService(), lunda).day_checks.courts, OWNER, ['2026-12-12'])

    assert replies[-1] == format_day(
        DAY, [VenueDay(Venue.SPARTAK, []), VenueDay(Venue.LUNDA, [], closed_after=date(2026, 12, 31))]
    )


def test_day_that_passed_while_waiting_for_api_is_answered_after_every_club_finished(make_bot, storage, caplog):
    spartak = FakeService(error=DayPassed(DAY))  # /courts в 23:57, очередь к API — до полуночи
    lunda = SlowService(slots=[slot(STADIUM, 'Крытые парные корты', 8)])
    chat, call = request(make_bot(spartak, lunda).day_checks.courts, OWNER, ['2026-12-12'])
    send_message = chat.bot.send_message.side_effect
    lunda_busy = []  # шла ли проверка Lunda, когда уходил ответ

    async def send_noting(chat_id, text, **options):
        lunda_busy.append(lunda.active)
        await send_message(chat_id, text, **options)

    chat.bot.send_message.side_effect = send_noting
    asyncio.run(call)

    assert chat.texts[-1] == '12.12.2026 уже прошло'
    assert lunda_busy[-1] == 0
    assert storage.pending() == []
    assert not [r for r in caplog.records if r.levelname == 'ERROR']


def test_check_interrupted_before_the_answer_stays_pending(make_bot, storage):
    service = FakeService(error=asyncio.CancelledError())  # бота остановили посреди проверки

    with pytest.raises(asyncio.CancelledError):
        send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'])

    [check] = storage.pending()
    assert (check.chat_id, check.day) == (OWNER, DAY)


def test_unexpected_error_of_one_club_is_shown_next_to_the_other(make_bot, storage, caplog):
    lunda = FakeService(slots=[slot(STADIUM, 'Крытые парные корты', 8)])
    bot = make_bot(FakeService(error=RuntimeError('сломалось внутри')), lunda)

    replies = send(bot.day_checks.courts, OWNER, ['2026-12-12'])

    assert replies[-1] == format_day(
        DAY, [VenueDay(Venue.SPARTAK, [], failed=True), VenueDay(Venue.LUNDA, lunda.slots)]
    )
    assert SPARTAK_FAILED in replies[-1].split('\n\n')
    assert storage.pending() == []
    [record] = caplog.records
    assert record.levelname == 'ERROR' and str(record.exc_info[1]) == 'сломалось внутри'


FOREIGN_CLUB = '00000000-0000-4000-8000-000000000002'
FOREIGN_SLOTS = {'result': {'clubSlots': [{'club': {'uid': FOREIGN_CLUB}, 'slotGroups': []}]}}


@pytest.mark.parametrize(
    ('responses', 'logged'),
    [
        ({'available-dates': httpx.Response(200, content=b'secret-body \xff')}, ['UnicodeDecodeError', 'secret-body']),
        (
            {
                'available-dates': httpx.Response(200, json={'result': {'maxDate': '2026-12-31'}}),
                'available-slots': httpx.Response(200, json=FOREIGN_SLOTS),
            },
            [FOREIGN_CLUB, SETTINGS.club_id],
        ),
    ],
)
@pytest.mark.parametrize('chat_id', [OWNER, USER])
def test_untrusted_lunda_response_is_only_in_the_log(make_bot, storage, caplog, responses, logged, chat_id):
    storage.add_user(USER, 'Аня', NOW)
    transport = httpx.MockTransport(lambda request: responses[request.url.path.rsplit('/', 1)[-1]])
    lunda = LundaSource(LundaApi(SETTINGS, request_delay=0, transport=transport), now=lambda: NOW)

    replies = send(make_bot(lunda=lunda).day_checks.courts, chat_id, ['lunda', '2026-12-12'])

    assert replies == [
        'Проверяю 12.12 (сб), это до полуминуты…',
        '12.12 (сб)\n\nСвязист: не удалось получить расписание, попробуй позже.',
    ]
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert 'ApiError: ' in warning.getMessage()
    assert all(detail in warning.getMessage() for detail in logged)


def test_telegram_timeout_on_intro_is_answered_and_not_pending(make_bot, storage):
    service = FakeService()

    replies = send(make_bot(service).day_checks.courts, OWNER, ['2026-12-12'], failures=1)  # «Проверяю…» не ушло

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
    storage.add_pending(OWNER, DAY, None)
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = run_job(make_bot(service).day_checks.resume_pending, data=storage.pending())

    assert service.days == [DAY]
    assert replies == ['Бот перезапускался, повторяю проверку на 12.12 (сб)…', any_club_answer(DAY, service.slots)]
    assert storage.pending() == []


def test_restart_repeats_interrupted_check_of_one_club_for_it_only(make_bot, storage):
    storage.add_pending(OWNER, DAY, Venue.LUNDA)
    service, lunda = FakeService(), FakeService()

    replies = run_job(make_bot(service, lunda).day_checks.resume_pending, data=storage.pending())

    assert (service.days, lunda.days) == ([], [DAY])
    assert replies[-1] == format_day(DAY, [VenueDay(Venue.LUNDA, [])])


def test_restart_drops_interrupted_check_for_a_past_day(make_bot, storage):
    storage.add_pending(OWNER, date(2026, 12, 6), None)
    service = FakeService()

    replies = run_job(make_bot(service).day_checks.resume_pending, data=storage.pending())

    assert service.days == []
    assert replies == ['Бот перезапускался, проверка на 06.12 (вс) не завершилась, а дата уже прошла.']
    assert storage.pending() == []


def test_restart_failure_of_one_check_does_not_stop_the_others(make_bot, storage, caplog):
    past = storage.add_pending(OWNER, date(2026, 12, 6), None)
    storage.add_pending(OWNER, DAY, None)

    replies = run_job(
        make_bot().day_checks.resume_pending, failures=1, data=storage.pending()
    )  # не ушло сообщение о прошедшей дате

    assert replies == ['Бот перезапускался, повторяю проверку на 12.12 (сб)…', any_club_answer(DAY)]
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
    check = storage.add_pending(user, DAY, None)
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
    storage.add_pending(user, day, None)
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
    assert first.texts[-1] == any_club_answer(DAY)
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
    bot = make_bot()
    assert send(bot.day_checks.courts, OWNER, ['2026-12-12'], failures=1) == [FAILED]  # «Проверяю…» не ушло

    assert send(bot.day_checks.courts, OWNER, ['2026-12-13'])[-1] == any_club_answer(date(2026, 12, 13))


@pytest.mark.parametrize(('args', 'venue'), [([], None), (['spartak'], Venue.SPARTAK), (['lunda'], Venue.LUNDA)])
def test_answer_for_a_day_has_the_watch_button_of_the_asked_club(make_bot, args, venue):
    chat, call = request(make_bot().day_checks.courts, OWNER, [*args, '2026-12-12'])

    asyncio.run(call)

    assert chat.markups == [None, watch_keyboard(venue, DAY)]  # под «Проверяю…» кнопки нет


def test_day_button_answer_has_the_watch_button(make_bot):
    pressed = press(make_bot().day_checks.day_button, OWNER, 'day:lunda:2026-12-12')

    assert pressed.markups == [None, watch_keyboard(Venue.LUNDA, DAY)]


def test_long_answer_has_the_watch_button_only_under_the_last_part(make_bot):
    many = [slot(HARD, f'Корт №{n} с длинным названием', hour) for hour in range(7, 23) for n in range(1, 11)]
    chat, call = request(make_bot(FakeService(slots=many)).day_checks.courts, OWNER, ['2026-12-12'])

    asyncio.run(call)

    _, *parts = chat.markups
    assert len(parts) > 1
    assert parts == [None] * (len(parts) - 1) + [watch_keyboard(None, DAY)]


def test_answer_repeated_after_restart_has_the_watch_button(make_bot, storage):
    storage.add_pending(OWNER, DAY, Venue.SPARTAK)
    chat = Chat(OWNER)
    context = SimpleNamespace(bot=chat.bot, job=SimpleNamespace(data=storage.pending()))

    asyncio.run(make_bot().day_checks.resume_pending(context))

    assert chat.markups == [None, watch_keyboard(Venue.SPARTAK, DAY)]


def test_day_that_passed_during_the_check_has_no_watch_button(make_bot):
    chat, call = request(make_bot(FakeService(error=DayPassed(DAY))).day_checks.courts, OWNER, ['2026-12-12'])

    asyncio.run(call)

    assert chat.texts[-1] == '12.12.2026 уже прошло'
    assert chat.markups == [None, None]
