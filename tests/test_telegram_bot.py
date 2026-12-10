import asyncio
import logging
import threading
import time
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Bot, Message, MessageEntity, Update
from telegram import Chat as TelegramChat
from telegram.error import NetworkError, TimedOut

from tennis_booking.bot_messages import DENIED, FAILED
from tennis_booking.models import Club, Court, MonthCheck, Service, Slot
from tennis_booking.responses import ApiError
from tennis_booking.storage import Storage
from tennis_booking.telegram_bot import (
    CONNECT_RETRIES,
    WATCH_INTERVAL,
    CourtsBot,
    month_to_watch,
    telegram_request,
)

OWNER = 111
STRANGER = 222
NOW = datetime(2026, 12, 7, 13, 0)
DAY = date(2026, 12, 12)
WATCH_DAY = datetime(2026, 12, 20, 9, 0)
JANUARY = date(2027, 1, 1)
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')
HARD = Club(id='hard', title='КРЫТЫЕ КОРТЫ ХАРД')


def slot(club: Club, court_title: str, hour: int, price: int = 3400, day: date = DAY) -> Slot:
    service = Service(id=f'{club.id}-small', title='до N человек', price=price)
    court = Court(club=club, id=court_title, title=court_title, service=service)
    return Slot(court=court, starts_at=datetime(day.year, day.month, day.day, hour), length_min=60, price=price)


class FakeService:
    def __init__(
        self,
        slots: list[Slot] = (),
        error: BaseException | None = None,
        first_slot: Slot | None = None,
        now: datetime = NOW,
    ) -> None:
        self.slots = list(slots)
        self.error = error
        self.first_slot = first_slot  # что найдёт check_month
        self.current = now
        self.days: list[date] = []
        self.months: list[date] = []

    def now(self) -> datetime:
        return self.current

    def check_month(self, month: date) -> MonthCheck:
        self.months.append(month)
        if self.error:
            raise self.error
        return MonthCheck(month=month, first_slot=self.first_slot)

    def slots_on(self, day: date) -> list[Slot]:
        self.days.append(day)
        if self.error:
            raise self.error
        return self.slots


class SlowService(FakeService):
    """Проверки дня и месяца идут по 50 мс, как запросы к API; `max_active` — сколько их шло одновременно."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def check_month(self, month: date) -> MonthCheck:
        self._call_api()
        return super().check_month(month)

    def slots_on(self, day: date) -> list[Slot]:
        self._call_api()
        return super().slots_on(day)

    def _call_api(self) -> None:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.05)
        with self.lock:
            self.active -= 1


@pytest.fixture
def storage(tmp_path):
    storage = Storage(tmp_path / 'state.sqlite3')
    yield storage
    storage.close()


@pytest.fixture
def make_bot(storage):
    def make_bot(service: FakeService | None = None) -> CourtsBot:
        return CourtsBot(service or FakeService(), storage, OWNER)

    return make_bot


class Chat:
    """Ответы бота в порядке отправки — и ответом на сообщение, и через `bot.send_message`.

    `failures` — сколько первых `send_message` упадут, как при обрыве связи с Telegram.
    """

    def __init__(self, chat_id: int, failures: int = 0) -> None:
        self.chat_id = chat_id
        self.failures = failures
        self.texts: list[str] = []
        self.message = SimpleNamespace(reply_text=AsyncMock(side_effect=self._reply))
        self.bot = SimpleNamespace(send_message=AsyncMock(side_effect=self._send))

    async def _reply(self, text: str) -> None:
        self.texts.append(text)

    async def _send(self, chat_id: int, text: str) -> None:
        assert chat_id == self.chat_id
        if self.failures:
            self.failures -= 1
            raise TimedOut()
        self.texts.append(text)


def send(
    handler, chat_id: int, args: list[str] = (), error: BaseException | None = None, failures: int = 0
) -> list[str]:
    """Вызывает обработчик бота как Telegram и возвращает тексты ответов."""
    chat = Chat(chat_id, failures)
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id), effective_message=chat.message)
    asyncio.run(handler(update, SimpleNamespace(args=list(args), error=error, bot=chat.bot)))
    return chat.texts


def run_job(job, failures: int = 0, data: object = None) -> list[str]:
    """Выполняет задачу JobQueue бота (`data` — её `job.data`) и возвращает тексты владельцу."""
    chat = Chat(OWNER, failures)
    asyncio.run(job(SimpleNamespace(bot=chat.bot, job=SimpleNamespace(data=data))))
    return chat.texts


def test_courts_replies_with_free_slots(make_bot, storage, caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = send(make_bot(service).courts, OWNER, ['2026-12-12'])

    assert service.days == [DAY]
    assert replies == [
        'Проверяю 12.12 (сб), это около минуты…',
        '12.12 (сб), свободных слотов: 1\n\nКРЫТЫЕ КОРТЫ ХАРД · до N человек\n07:00  Корт №1 — 3400₽',
    ]
    assert storage.pending() == []
    assert [r.getMessage().split(' за ')[0] for r in caplog.records] == [
        '/courts 2026-12-12: проверяю',
        '/courts 2026-12-12: 1 слотов',
    ]


def test_courts_explains_bad_date_without_calling_api(make_bot, storage):
    service = FakeService()

    replies = send(make_bot(service).courts, OWNER, ['завтра'])

    assert service.days == []
    assert replies == ['Не понял дату «завтра». Формат: /courts 2026-12-12']
    assert storage.pending() == []


def test_courts_reports_api_error(make_bot, storage, caplog):
    service = FakeService(error=ApiError('1C: Сервер временно не доступен'))

    replies = send(make_bot(service).courts, OWNER, ['2026-12-12'])

    assert replies[-1] == 'Не удалось получить расписание: 1C: Сервер временно не доступен\nПопробуй позже.'
    assert storage.pending() == []
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert 'Сервер временно не доступен' in warning.getMessage()


def test_courts_explains_day_that_passed_while_waiting_for_api(make_bot, storage, caplog):
    service = FakeService(error=ValueError('12.12.2026 уже прошло'))  # /courts в 23:57, очередь к API — до полуночи

    replies = send(make_bot(service).courts, OWNER, ['2026-12-12'])

    assert replies[-1] == '12.12.2026 уже прошло'
    assert storage.pending() == []
    assert not [r for r in caplog.records if r.levelname == 'ERROR']


@pytest.mark.parametrize('command', ['courts', 'help', 'status'])
def test_stranger_is_denied(command, make_bot):
    service = FakeService()

    replies = send(getattr(make_bot(service), command), STRANGER, ['2026-12-12'])

    assert replies == [DENIED]
    assert service.days == []


def test_help_for_owner(make_bot):
    [reply] = send(make_bot().help, OWNER)

    assert '/courts' in reply


def test_refusal_is_logged_without_telegram_id(caplog, make_bot):
    caplog.set_level(logging.INFO, logger='tennis_booking')

    send(make_bot().courts, STRANGER, ['2026-12-12'])

    assert 'Отказ чужому чату' in caplog.text
    assert str(STRANGER) not in caplog.text


def test_unhandled_error_is_logged_with_traceback_and_reported_to_user(caplog, make_bot):
    failure = RuntimeError('сломалось внутри')

    replies = send(make_bot().on_error, OWNER, error=failure)

    [record] = caplog.records
    assert record.levelname == 'ERROR' and record.exc_info[1] is failure
    assert replies == [FAILED]


def test_check_interrupted_before_the_answer_stays_pending(make_bot, storage):
    service = FakeService(error=asyncio.CancelledError())  # бота остановили посреди проверки

    with pytest.raises(asyncio.CancelledError):
        send(make_bot(service).courts, OWNER, ['2026-12-12'])

    [check] = storage.pending()
    assert (check.chat_id, check.day) == (OWNER, DAY)


def test_unexpected_error_in_check_is_answered_and_not_pending(make_bot, storage, caplog):
    replies = send(make_bot(FakeService(error=RuntimeError('сломалось внутри'))).courts, OWNER, ['2026-12-12'])

    assert replies == ['Проверяю 12.12 (сб), это около минуты…', FAILED]
    assert storage.pending() == []
    [record] = caplog.records
    assert record.levelname == 'ERROR' and str(record.exc_info[1]) == 'сломалось внутри'


def test_telegram_timeout_on_intro_is_answered_and_not_pending(make_bot, storage):
    service = FakeService()

    replies = send(make_bot(service).courts, OWNER, ['2026-12-12'], failures=1)  # 09.12: «Проверяю…» не ушло

    assert service.days == []
    assert replies == [FAILED]
    assert storage.pending() == []


def test_check_without_any_answer_stays_pending(make_bot, storage, caplog):
    # не ушло даже FAILED — повторим после рестарта; в on_error не пробрасываем, иначе он отправил бы FAILED ещё раз
    replies = send(make_bot().courts, OWNER, ['2026-12-12'], failures=2)

    assert replies == []
    assert len(storage.pending()) == 1
    assert [r.getMessage() for r in caplog.records if r.levelname == 'ERROR'] == [
        '/courts 2026-12-12: необработанная ошибка',
        '/courts 2026-12-12: не ушёл даже ответ об ошибке, повторю после старта',
    ]


def test_restart_repeats_interrupted_check_and_answers(make_bot, storage):
    storage.add_pending(OWNER, DAY)
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = run_job(make_bot(service).resume_pending, data=storage.pending())

    assert service.days == [DAY]
    assert replies == [
        'Бот перезапускался, повторяю проверку на 12.12 (сб)…',
        '12.12 (сб), свободных слотов: 1\n\nКРЫТЫЕ КОРТЫ ХАРД · до N человек\n07:00  Корт №1 — 3400₽',
    ]
    assert storage.pending() == []


def test_restart_drops_interrupted_check_for_a_past_day(make_bot, storage):
    storage.add_pending(OWNER, date(2026, 12, 6))
    service = FakeService()

    replies = run_job(make_bot(service).resume_pending, data=storage.pending())

    assert service.days == []
    assert replies == ['Бот перезапускался, проверка на 06.12 (вс) не завершилась, а дата уже прошла.']
    assert storage.pending() == []


def test_restart_without_pending_checks_sends_nothing(make_bot):
    assert run_job(make_bot().resume_pending, data=[]) == []


def test_restart_failure_of_one_check_does_not_stop_the_others(make_bot, storage, caplog):
    past = storage.add_pending(OWNER, date(2026, 12, 6))
    storage.add_pending(OWNER, DAY)

    replies = run_job(
        make_bot().resume_pending, failures=1, data=storage.pending()
    )  # не ушло сообщение о прошедшей дате

    assert replies == [
        'Бот перезапускался, повторяю проверку на 12.12 (сб)…',
        '12.12 (сб): свободных кортов нет — всё занято или запись ещё не открыта.',
    ]
    assert storage.pending() == [past]  # без ответа — повторим при следующем старте
    [record] = [r for r in caplog.records if r.levelname == 'ERROR']
    assert isinstance(record.exc_info[1], TimedOut)


def test_api_is_called_by_one_check_at_a_time(make_bot, storage):
    days = [date(2026, 12, 21), date(2026, 12, 22)]
    for day in days:
        storage.add_pending(OWNER, day)
    service = SlowService(now=WATCH_DAY)
    bot = make_bot(service)

    async def start() -> None:  # как после рестарта: повтор проверок и проверка месяца одновременно
        context = SimpleNamespace(bot=Chat(OWNER).bot, job=SimpleNamespace(data=storage.pending()))
        await asyncio.gather(bot.resume_pending(context), bot.watch_next_month(context))

    asyncio.run(start())

    assert sorted(service.days) == days
    assert service.months == [JANUARY]
    assert service.max_active == 1


@pytest.mark.parametrize(
    ('today', 'month'),
    [
        (date(2026, 12, 19), None),
        (date(2026, 12, 20), JANUARY),
        (date(2026, 12, 31), JANUARY),
        (date(2027, 1, 20), date(2027, 2, 1)),
        (date(2027, 2, 28), date(2027, 3, 1)),
    ],
)
def test_month_to_watch(today, month):
    assert month_to_watch(today) == month


def test_watch_does_not_check_before_the_20th(make_bot):
    service = FakeService(now=datetime(2026, 12, 19, 23, 0))

    assert run_job(make_bot(service).watch_next_month) == []
    assert service.months == []


def test_watch_sends_nothing_while_month_is_closed(make_bot, storage):
    service = FakeService(now=WATCH_DAY)
    bot = make_bot(service)

    assert run_job(bot.watch_next_month) == []
    assert service.months == [JANUARY]
    assert storage.notified_at(JANUARY) is None
    assert send(bot.status, OWNER) == [
        'Слежу за записью на 01.2027, проверяю раз в час.\nПоследняя проверка 20.12 09:00: свободных слотов нет.'
    ]


def test_watch_notifies_once_when_month_opens(make_bot, storage):
    service = FakeService(now=WATCH_DAY, first_slot=slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3)))
    bot = make_bot(service)

    first = run_job(bot.watch_next_month)
    second = run_job(bot.watch_next_month)

    assert first == [
        'Открылась запись на 01.2027.\n'
        'Первый найденный свободный слот: 03.01 (вс) 10:00, КРЫТЫЕ КОРТЫ ХАРД, Корт №1 — 3400₽ (до N человек)\n'
        'Все слоты на этот день: /courts 2027-01-03'
    ]
    assert second == []
    assert service.months == [JANUARY]  # после уведомления месяц больше не проверяем
    assert storage.notified_at(JANUARY) == WATCH_DAY
    assert send(bot.status, OWNER) == ['Запись на 01.2027 открыта, уведомление отправлено 20.12 09:00.']


def test_unsent_notification_is_not_reported_as_no_slots(make_bot, storage):
    service = FakeService(now=WATCH_DAY)
    bot = make_bot(service)
    run_job(bot.watch_next_month)  # в 09:00 слотов нет
    service.current = datetime(2026, 12, 20, 10, 0)
    service.first_slot = slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3))

    with pytest.raises(TimedOut):
        run_job(bot.watch_next_month, failures=1)

    assert storage.notified_at(JANUARY) is None  # повторим через час
    [reply] = send(bot.status, OWNER)
    assert 'Проверка 20.12 10:00 нашла свободный слот 03.01 (вс) 10:00 — запись открыта' in reply
    assert 'уведомление не ушло: Timed out' in reply


def test_unexpected_watch_error_is_reported_by_status(make_bot, storage):
    bot = make_bot(FakeService(now=WATCH_DAY, error=ValueError('Expecting value: line 1 column 1 (char 0)')))

    with pytest.raises(ValueError):  # в лог с трейсбеком — через on_error
        run_job(bot.watch_next_month)

    assert storage.notified_at(JANUARY) is None
    [reply] = send(bot.status, OWNER)
    assert reply.endswith('Последняя проверка 20.12 09:00 не удалась: Expecting value: line 1 column 1 (char 0)')


def test_watch_api_error_is_not_a_notification(make_bot, storage, caplog):
    bot = make_bot(FakeService(now=WATCH_DAY, error=ApiError('1C: Сервер временно не доступен')))

    assert run_job(bot.watch_next_month) == []
    assert storage.notified_at(JANUARY) is None
    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert 'Сервер временно не доступен' in warning.getMessage()
    [reply] = send(bot.status, OWNER)
    assert reply.endswith('не удалась: 1C: Сервер временно не доступен')


def test_job_error_without_update_is_only_logged(make_bot, caplog):
    asyncio.run(make_bot().on_error(None, SimpleNamespace(error=RuntimeError('упало в задаче'))))  # у задачи нет update

    [record] = caplog.records
    assert record.levelname == 'ERROR'


def test_background_jobs_start_right_away_even_if_the_job_queue_starts_late(make_bot):
    app = make_bot().application('1:test')
    resume, watch = app.job_queue.jobs()

    async def start() -> datetime:
        await app.job_queue.start()  # в боте — после getMe и deleteWebhook, через секунды после регистрации
        first_watch = watch.next_t
        await app.job_queue.stop()
        return first_watch

    first_watch = asyncio.run(start())

    assert [resume.name, watch.name] == ['resume_pending', 'watch_next_month']
    assert resume.job.misfire_grace_time is None and watch.job.misfire_grace_time is None  # опоздание не пропуск
    assert first_watch <= datetime.now(UTC)
    assert watch.job.trigger.interval == WATCH_INTERVAL


def test_restart_repeats_only_checks_interrupted_before_the_start(make_bot, storage):
    interrupted = storage.add_pending(OWNER, DAY)
    app = make_bot().application('1:test')
    storage.add_pending(OWNER, date(2026, 12, 13))  # /courts из очереди Telegram: на него ответит свой обработчик

    resume, _ = app.job_queue.jobs()

    assert resume.data == [interrupted]


def telegram_update(text: str, edited: bool) -> Update:
    entities = [MessageEntity(MessageEntity.BOT_COMMAND, 0, len(text.split()[0]))] if text.startswith('/') else None
    message = Message(1, NOW, TelegramChat(OWNER, TelegramChat.PRIVATE), text=text, entities=entities)
    return Update(1, edited_message=message) if edited else Update(1, message=message)


@pytest.mark.parametrize('text', ['/courts 2026-12-12', '/status', '/help', 'привет'])
def test_edited_message_is_ignored(make_bot, text):
    app = make_bot().application('1:test')

    def handled(update: Update) -> bool:
        update.effective_message.set_bot(SimpleNamespace(username='courts_bot'))  # без getMe
        return any(handler.check_update(update) for handler in app.handlers[0])

    assert handled(telegram_update(text, edited=False))
    assert not handled(telegram_update(text, edited=True))


def test_telegram_request_retries_broken_tls_handshake(monkeypatch):
    # как 10.12 на VPS: TCP-соединение есть, TLS-рукопожатие обрывается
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
