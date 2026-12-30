"""Общее для тестов бота: фейковый сервис, чат и вызов обработчиков как из Telegram."""

import asyncio
import threading
import time
from collections.abc import Coroutine
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram import Chat as TelegramChat
from telegram import InaccessibleMessage
from telegram.error import BadRequest, TimedOut

from tennis_booking.bot_messages import VenueDay, format_day
from tennis_booking.models import Club, Court, MonthCheck, Service, Slot, Venue
from tennis_booking.storage import Storage, UserStatus

OWNER = 111
USER = 222
NOW = datetime(2026, 12, 7, 13, 0)
DAY = date(2026, 12, 12)
MESSAGE_ID = 7  # сообщение с нажатой кнопкой
WATCH_DAY = datetime(2026, 12, 20, 9, 0)
JANUARY = date(2027, 1, 1)
HARD = Club(id='hard', title='КРЫТЫЕ КОРТЫ ХАРД')
STADIUM = Club(id='stadium', title='Стадион «Связист»')  # клуб Lunda


def slot(club: Club, court_title: str, hour: int, price: int = 3400, day: date = DAY) -> Slot:
    service = Service(id=f'{club.id}-small', title='до N человек', price=price)
    court = Court(club=club, id=court_title, title=court_title, service=service)
    return Slot(court=court, starts_at=datetime(day.year, day.month, day.day, hour), length_min=60, price=price)


def any_club_answer(day: date, spartak: list[Slot] = (), lunda: list[Slot] = ()) -> str:
    """Ответ /courts по любому клубу, когда оба ответили."""
    return format_day(day, [VenueDay(Venue.SPARTAK, list(spartak)), VenueDay(Venue.LUNDA, list(lunda))])


def add_users(storage: Storage, *statuses: UserStatus) -> list[int]:
    """Пользователи 1001, 1002, … с этими статусами, в порядке прихода."""
    chat_ids = []
    for n, status in enumerate(statuses, start=1):
        storage.add_user(1000 + n, f'Игрок {n}', datetime(2026, 12, 11, 10) + timedelta(minutes=n))
        storage.set_user_status(1000 + n, status)
        chat_ids.append(1000 + n)
    return chat_ids


class FakeService:
    def __init__(
        self,
        slots: list[Slot] = (),
        error: BaseException | None = None,
        first_slot: Slot | None = None,
        now: datetime = NOW,
        last: date = date(2027, 1, 31),
    ) -> None:
        self.slots = list(slots)
        self.last = last  # что вернёт last_day
        self.error = error
        self.first_slot = first_slot  # что найдёт check_month
        self.current = now
        self.days: list[date] = []
        self.months: list[date] = []

    def now(self) -> datetime:
        return self.current

    def last_day(self) -> date:
        if self.error:
            raise self.error
        return self.last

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


class Chat:
    """Ответы бота в порядке отправки — и ответом на сообщение, и через `bot.send_message`.

    `failures` — сколько первых `send_message` упадут, как при обрыве связи с Telegram.
    """

    def __init__(self, chat_id: int, failures: int = 0) -> None:
        self.chat_id = chat_id
        self.failures = failures
        self.texts: list[str] = []
        self.markups: list[object] = []  # клавиатуры ответов, по одной на текст; None — без клавиатуры
        self.message = SimpleNamespace(reply_text=AsyncMock(side_effect=self._reply), reply_markup=None)
        self.chat = SimpleNamespace(id=chat_id, send_message=AsyncMock(side_effect=self._reply))
        self.bot = SimpleNamespace(send_message=AsyncMock(side_effect=self._send))

    async def _reply(self, text: str, reply_markup: object = None) -> None:
        self.texts.append(text)
        self.markups.append(reply_markup)

    async def _send(self, chat_id: int, text: str, reply_markup: object = None, **options: object) -> None:
        assert chat_id == self.chat_id
        if self.failures:
            self.failures -= 1
            raise TimedOut()
        await self._reply(text, reply_markup)


def request(
    handler, chat_id: int, args: list[str] = (), error: BaseException | None = None, failures: int = 0
) -> tuple[Chat, Coroutine]:
    """Вызов обработчика бота как из Telegram, ещё не запущенный, — для одновременных сообщений — и чат ответов."""
    chat = Chat(chat_id, failures)
    update = SimpleNamespace(
        effective_chat=chat.chat,
        effective_user=SimpleNamespace(full_name='Аня Петрова', username='anya'),
        effective_message=chat.message,
    )
    return chat, handler(update, SimpleNamespace(args=list(args), error=error, bot=chat.bot))


def send(
    handler, chat_id: int, args: list[str] = (), error: BaseException | None = None, failures: int = 0
) -> list[str]:
    """Вызывает обработчик бота как Telegram и возвращает тексты ответов."""
    chat, call = request(handler, chat_id, args, error, failures)
    asyncio.run(call)
    return chat.texts


class Recipients:
    """Бот для рассылки уведомления: `received` — кому ушло, `markups` — с какими клавиатурами, `errors` — чем по
    очереди падает отправка в чат."""

    def __init__(self, errors: dict[int, list[Exception]] | None = None, venue: Venue = Venue.SPARTAK) -> None:
        self.errors = errors or {}
        self.received: list[int] = []
        self.markups: list[object] = []
        bot = SimpleNamespace(send_message=self._send)
        self.context = SimpleNamespace(bot=bot, job=SimpleNamespace(data=venue))  # контекст задачи слежения за клубом

    async def _send(self, chat_id: int, text: str, reply_markup: object = None) -> None:
        if self.errors.get(chat_id):
            raise self.errors[chat_id].pop(0)
        self.received.append(chat_id)
        self.markups.append(reply_markup)


def run_job(job, failures: int = 0, data: object = None) -> list[str]:
    """Выполняет задачу JobQueue бота (`data` — её `job.data`) и возвращает тексты владельцу."""
    chat = Chat(OWNER, failures)
    asyncio.run(job(SimpleNamespace(bot=chat.bot, job=SimpleNamespace(data=data))))
    return chat.texts


class Press(Chat):
    """Нажатие inline-кнопки `data` в сообщении бота: ответы — в `texts`, новая клавиатура того же сообщения — в
    `edited`, `answered` — сколько раз сняты «часики». `edit_error` — ответ Telegram на правку."""

    def __init__(self, chat_id: int, data: str, edit_error: BadRequest | None = None) -> None:
        super().__init__(chat_id)
        self.edit_error = edit_error
        self.edited: list[object] = []
        self.answered = 0
        self.query = SimpleNamespace(
            data=data,
            message=InaccessibleMessage(TelegramChat(chat_id, TelegramChat.PRIVATE), MESSAGE_ID),
            answer=AsyncMock(side_effect=self._answer),
        )
        self.bot.edit_message_reply_markup = self._edit

    async def _answer(self, text: str | None = None) -> None:
        self.answered += 1

    async def _edit(self, chat_id: int, message_id: int, reply_markup: object) -> None:
        assert (chat_id, message_id) == (self.chat_id, MESSAGE_ID)
        self.edited.append(reply_markup)
        if self.edit_error:
            raise self.edit_error


def press(handler, chat_id: int, data: str, edit_error: BadRequest | None = None) -> Press:
    """Вызывает обработчик inline-кнопки `data`, как Telegram.

    Сообщение с кнопкой — старое, Telegram прислал его недоступным: effective_message у PTB тогда None.
    """
    pressed = Press(chat_id, data, edit_error)
    update = SimpleNamespace(
        effective_chat=pressed.chat,
        effective_message=None,
        callback_query=pressed.query,
    )
    asyncio.run(handler(update, SimpleNamespace(bot=pressed.bot)))
    return pressed
