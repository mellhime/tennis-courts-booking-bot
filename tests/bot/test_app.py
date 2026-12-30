import asyncio
from datetime import UTC, date, datetime, timedelta
from operator import attrgetter
from types import SimpleNamespace

import pytest
from telegram import Bot, CallbackQuery, Message, MessageEntity, Update
from telegram import Chat as TelegramChat
from telegram import User as TelegramUser
from telegram.error import BadRequest, Conflict, NetworkError, TelegramError

from tennis_booking.bot.app import CONNECT_RETRIES, telegram_request
from tennis_booking.bot.day_watch import DAY_WATCH_INTERVAL
from tennis_booking.bot.watch import WATCH_INTERVAL
from tennis_booking.bot_messages import FAILED
from tennis_booking.models import Venue
from tests.bot.helpers import DAY, JANUARY, NOW, OWNER, USER, WATCH_DAY, Chat, SlowService, request, send


def test_unhandled_error_is_logged_with_traceback_and_reported_to_user(caplog, make_bot):
    failure = RuntimeError('сломалось внутри')

    replies = send(make_bot().on_error, OWNER, error=failure)

    [record] = caplog.records
    assert record.levelname == 'ERROR' and record.exc_info[1] is failure
    assert replies == [FAILED]


def test_api_is_called_by_one_check_at_a_time(make_bot, storage):
    days = [date(2026, 12, 21), date(2026, 12, 22)]
    for day in days:
        storage.add_pending(OWNER, day, None)
    service = SlowService(now=WATCH_DAY)
    bot = make_bot(service)

    async def start() -> None:  # как после рестарта: повтор проверок и проверка месяца одновременно
        bot_api = Chat(OWNER).bot
        resume = SimpleNamespace(bot=bot_api, job=SimpleNamespace(data=storage.pending()))
        watch = SimpleNamespace(bot=bot_api, job=SimpleNamespace(data=Venue.SPARTAK))
        await asyncio.gather(bot.day_checks.resume_pending(resume), bot.watch.watch_next_month(watch))

    asyncio.run(start())

    assert sorted(service.days) == days
    assert service.months == [JANUARY]
    assert service.max_active == 1


@pytest.mark.parametrize('failure', [RuntimeError('упало в задаче'), NetworkError('Bad Gateway')])
def test_job_error_without_update_is_only_logged(make_bot, caplog, failure):
    context = SimpleNamespace(error=failure, job=SimpleNamespace(data=Venue.SPARTAK))

    asyncio.run(make_bot().on_error(None, context))  # у задачи нет update

    [record] = caplog.records
    assert record.levelname == 'ERROR' and record.exc_info[1] is failure


def fail_polling(bot, error: TelegramError) -> None:
    """Ошибка получения обновлений: PTB передаёт её обработчику ошибок без update и без задачи."""
    asyncio.run(bot.application('1:test').process_error(update=None, error=error))


def test_temporary_polling_error_is_one_warning_without_traceback(make_bot, caplog):
    fail_polling(make_bot(), NetworkError('Bad Gateway'))

    [record] = caplog.records
    assert record.levelname == 'WARNING' and record.exc_info is None
    assert record.getMessage() == 'Telegram не ответил на получение обновлений, библиотека повторит: Bad Gateway'


@pytest.mark.parametrize('failure', [BadRequest('Bad Request'), Conflict('второй экземпляр бота')])
def test_permanent_polling_error_is_logged_with_traceback(make_bot, caplog, failure):
    fail_polling(make_bot(), failure)

    [record] = caplog.records
    assert record.levelname == 'ERROR' and record.exc_info[1] is failure


def test_background_jobs_start_right_away_even_if_the_job_queue_starts_late(make_bot):
    app = make_bot().application('1:test')
    resume, *watches = app.job_queue.jobs()
    watches = [watch for watch in watches if watch.name.startswith('watch_next_month')]

    async def start() -> list[datetime]:
        await app.job_queue.start()  # в боте — после getMe и deleteWebhook, через секунды после регистрации
        first_watches = [watch.next_t for watch in watches]
        await app.job_queue.stop()
        return first_watches

    first_watches = asyncio.run(start())

    assert resume.name == 'resume_pending'
    assert [(watch.name, watch.data) for watch in watches] == [
        ('watch_next_month spartak', Venue.SPARTAK),  # своя задача на клуб: долгий «Спартак» не держит Lunda
        ('watch_next_month lunda', Venue.LUNDA),
    ]
    for job in [resume, *watches]:
        assert job.job.misfire_grace_time is None  # опоздание не пропуск
    assert all(first <= datetime.now(UTC) for first in first_watches)
    assert all(watch.job.trigger.interval == WATCH_INTERVAL for watch in watches)


def test_day_watch_starts_right_away_for_each_club(make_bot):
    bot = make_bot()
    app = bot.application('1:test')
    rounds = [job for job in app.job_queue.jobs() if job.callback == bot.day_watch.watch_days]

    async def start() -> list[datetime]:
        await app.job_queue.start()
        first_rounds = [job.next_t for job in rounds]
        await app.job_queue.stop()
        return first_rounds

    first_rounds = asyncio.run(start())

    assert [(job.name, job.data) for job in rounds] == [
        ('watch_days spartak', Venue.SPARTAK),
        ('watch_days lunda', Venue.LUNDA),
    ]
    assert all(first <= datetime.now(UTC) for first in first_rounds)
    assert all(job.job.trigger.interval == DAY_WATCH_INTERVAL == timedelta(minutes=30) for job in rounds)
    assert all(job.job.misfire_grace_time is None for job in rounds)


@pytest.mark.parametrize('venue', list(Venue))
def test_day_watch_shares_the_club_queue_with_courts(make_bot, storage, venue):
    services = {Venue.SPARTAK: SlowService(now=NOW), Venue.LUNDA: SlowService(now=NOW)}
    bot = make_bot(services[Venue.SPARTAK], services[Venue.LUNDA])
    watched = date(2026, 12, 13)
    storage.watch(OWNER, watched, [venue], limit=3)

    async def together() -> None:
        chat, courts = request(bot.day_checks.courts, OWNER, [venue, DAY.isoformat()])
        watch = SimpleNamespace(bot=chat.bot, job=SimpleNamespace(data=venue))
        await asyncio.gather(courts, bot.day_watch.watch_days(watch))

    asyncio.run(together())

    assert sorted(services[venue].days) == [DAY, watched]
    assert services[venue].max_active == 1


def test_restart_repeats_only_checks_interrupted_before_the_start(make_bot, storage):
    interrupted = storage.add_pending(OWNER, DAY, None)
    app = make_bot().application('1:test')
    storage.add_pending(OWNER, date(2026, 12, 13), None)  # /courts из очереди Telegram: на него ответит свой обработчик

    resume, *_ = app.job_queue.jobs()

    assert resume.data == [interrupted]


def telegram_update(
    text: str, edited: bool = False, chat_type: str = TelegramChat.PRIVATE, chat_id: int = OWNER
) -> Update:
    entities = [MessageEntity(MessageEntity.BOT_COMMAND, 0, len(text.split()[0]))] if text.startswith('/') else None
    message = Message(1, NOW, TelegramChat(chat_id, chat_type), text=text, entities=entities)
    message.set_bot(SimpleNamespace(username='courts_bot'))  # без getMe
    return Update(1, edited_message=message) if edited else Update(1, message=message)


def callbacks(app, update: Update) -> list:
    """Обработчики, которые возьмут `update`, в порядке проверки; сработает первый."""
    return [handler.callback for handler in app.handlers[0] if handler.check_update(update)]


@pytest.mark.parametrize('text', ['/start', '/courts 2026-12-12', '/status', '/help', 'привет'])
def test_edited_message_is_ignored(make_bot, text):
    app = make_bot().application('1:test')

    assert callbacks(app, telegram_update(text, edited=False))
    assert not callbacks(app, telegram_update(text, edited=True))


@pytest.mark.parametrize(
    ('text', 'chat_id', 'callback'),
    [
        ('/start', OWNER, 'access.start'),  # не в общий обработчик
        ('/help', OWNER, 'access.help'),
        ('привет', OWNER, 'access.help'),
        ('/users', OWNER, 'access.users'),
        ('/users', USER, 'access.help'),  # не владельцу — как любое другое сообщение
        ('Спартак', OWNER, 'day_checks.club_button'),  # кнопки внизу
        ('Связист', OWNER, 'day_checks.club_button'),
        ('Lunda', OWNER, 'day_checks.club_button'),  # из клавиатуры, оставшейся у пользователя
        ('Любой клуб', OWNER, 'day_checks.club_button'),
        ('Статус', OWNER, 'watch.status'),
        ('Справка', OWNER, 'access.help'),
        ('lunda', OWNER, 'access.help'),  # кнопка — только точный текст
    ],
)
def test_message_goes_to_its_handler(make_bot, text, chat_id, callback):
    bot = make_bot()

    first = callbacks(bot.application('1:test'), telegram_update(text, chat_id=chat_id))[0]

    assert first == attrgetter(callback)(bot)


@pytest.mark.parametrize(
    ('data', 'handlers'),
    [
        ('block:1001:0', ['user_button']),
        ('unblock:-5:2', ['user_button']),
        ('users:1', ['users_page_button']),
        ('block:1001', []),  # кнопка из /users до страниц: не поддерживаем, владелец вызовет /users заново
        ('block:x:0', []),
    ],
)
def test_users_buttons_go_to_their_handler(make_bot, data, handlers):
    bot = make_bot()
    app = bot.application('1:test')
    query = CallbackQuery('1', TelegramUser(OWNER, 'Владелец', is_bot=False), 'chat', data=data)
    update = Update(1, callback_query=query)

    assert [handler.__name__ for handler in callbacks(app, update)] == handlers


@pytest.mark.parametrize(
    ('data', 'handlers'),
    [
        ('cal:any:2027-01:2027-01-31', ['month_button']),
        ('day:lunda:2026-12-12', ['day_button']),
        ('noop', ['answer_quietly']),  # снять «часики», и только
        ('day:luna:2026-12-12', []),  # не наша кнопка
        ('pick:lunda:2027-01', ['pick_button']),
        ('pick:any:2027-01', []),  # уведомление — всегда об одном клубе
    ],
)
def test_calendar_buttons_go_to_their_handler(make_bot, data, handlers):
    app = make_bot().application('1:test')
    query = CallbackQuery('1', TelegramUser(OWNER, 'Владелец', is_bot=False), 'chat', data=data)

    assert [handler.__name__ for handler in callbacks(app, Update(1, callback_query=query))] == handlers


@pytest.mark.parametrize('data', ['day:lunda:2026-12-12', 'pick:lunda:2027-01'])
def test_buttons_that_wait_for_the_club_api_do_not_block_the_bot(make_bot, data):
    app = make_bot().application('1:test')
    query = CallbackQuery('1', TelegramUser(OWNER, 'Владелец', is_bot=False), 'chat', data=data)

    [handler] = [handler for handler in app.handlers[0] if handler.check_update(Update(1, callback_query=query))]

    assert handler.block is False


def test_messages_outside_private_chats_are_ignored(make_bot):
    app = make_bot().application('1:test')

    assert not callbacks(app, telegram_update('/courts 2026-12-12', chat_type=TelegramChat.GROUP))


def test_telegram_request_retries_broken_tls_handshake(monkeypatch):
    # TCP-соединение есть, TLS-рукопожатие обрывается
    monkeypatch.setattr('httpcore._async.connection.RETRIES_BACKOFF_FACTOR', 0)  # без пауз 0,5 и 1 с между попытками
    connections = 0

    async def drop(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal connections
        connections += 1
        writer.close()

    async def get_me() -> None:
        server = await asyncio.start_server(drop, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        request = telegram_request(pool_size=1)
        await request.initialize()
        try:
            await Bot('1:test', base_url=f'https://127.0.0.1:{port}/bot', request=request).get_me()
        finally:
            await request.shutdown()
            server.close()

    with pytest.raises(NetworkError, match='ConnectError'):
        asyncio.run(get_me())
    assert connections == 1 + CONNECT_RETRIES


@pytest.mark.parametrize(
    ('data', 'handlers'),
    [
        ('watch:any:2026-12-12', ['watch_button']),
        ('watch:spartak:2026-12-12', ['watch_button']),
        ('watch:lunda:2026-12-12', ['watch_button']),
        ('watch:luna:2026-12-12', []),
        ('watch:any:2026-12', []),
    ],
)
def test_watch_button_goes_to_its_handler_and_does_not_block_the_bot(make_bot, data, handlers):
    app = make_bot().application('1:test')
    query = CallbackQuery('1', TelegramUser(OWNER, 'Владелец', is_bot=False), 'chat', data=data)

    found = [handler for handler in app.handlers[0] if handler.check_update(Update(1, callback_query=query))]

    assert [handler.callback.__name__ for handler in found] == handlers
    assert all(handler.block is False for handler in found)  # проверка после подписки идёт до полуминуты


@pytest.mark.parametrize(
    ('data', 'handlers'),
    [
        ('unwatch:2026-12-12', ['unwatch_button']),  # и не «Следить»
        ('unwatch:any:2026-12-12', []),
        ('unwatch:2026-12', []),
    ],
)
def test_unwatch_button_goes_to_its_handler(make_bot, data, handlers):
    app = make_bot().application('1:test')
    query = CallbackQuery('1', TelegramUser(OWNER, 'Владелец', is_bot=False), 'chat', data=data)

    assert [handler.__name__ for handler in callbacks(app, Update(1, callback_query=query))] == handlers
