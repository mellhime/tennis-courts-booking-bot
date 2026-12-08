"""Telegram-бот: свободные корты на дату. Пока отвечает только владельцу."""

import asyncio
import logging
import string
import time
from datetime import date

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from tennis_booking.court_service import CourtService
from tennis_booking.models import Slot
from tennis_booking.responses import ApiError

TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов
WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
HELP = (
    'Свободные корты ТЦ «Спартак» по тарифу «до N человек».\n\n'
    '/courts ГГГГ-ММ-ДД — свободные корты на дату, например /courts 2026-12-12. Ответ — примерно через минуту.\n'
    '/help — эта справка.'
)
DENIED = 'Бот пока закрытый.'
FAILED = 'Что-то сломалось, попробуй ещё раз.'
EDGE_CHARS = string.punctuation + '«»“”„'  # случайные точки, запятые и кавычки вокруг даты

log = logging.getLogger(__name__)


class CourtsBot:
    def __init__(self, service: CourtService, owner_chat_id: int) -> None:
        self.service = service
        self.owner_chat_id = owner_chat_id

    def application(self, token: str) -> Application:
        app = Application.builder().token(token).build()
        app.add_handler(CommandHandler('courts', self.courts))
        app.add_handler(MessageHandler(filters.ALL, self.help))  # /start, /help и любое другое сообщение
        app.add_error_handler(self.on_error)
        return app

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._deny_stranger(update):
            return
        log.info('/help')
        await update.effective_message.reply_text(HELP)

    async def courts(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._deny_stranger(update):
            return
        message = update.effective_message
        try:
            day = parse_day(context.args, today=self.service.now().date())
        except ValueError as error:
            log.info('/courts %s: %s', ' '.join(context.args), error)
            await message.reply_text(str(error))
            return

        await message.reply_text(f'Проверяю {day_title(day)}, это около минуты…')
        log.info('/courts %s: проверяю', day)
        started = time.monotonic()
        try:
            slots = await asyncio.to_thread(self.service.slots_on, day)  # клиент синхронный, не блокируем бота
        except (ApiError, OSError) as error:
            log.warning('/courts %s: ошибка за %.0f с: %s', day, time.monotonic() - started, error)
            await message.reply_text(f'Не удалось получить расписание: {error}\nПопробуй позже.')
            return
        log.info('/courts %s: %d слотов за %.0f с', day, len(slots), time.monotonic() - started)
        for chunk in split_message(format_day(day, slots)):
            await message.reply_text(chunk)

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Необработанное исключение в обработчике: в лог с трейсбеком, пользователю — что запрос не выполнен."""
        log.error('Необработанная ошибка в обработчике', exc_info=context.error)
        message = getattr(update, 'effective_message', None)
        if message:
            await message.reply_text(FAILED)

    async def _deny_stranger(self, update: Update) -> bool:
        if update.effective_chat.id == self.owner_chat_id:
            return False
        log.info('Отказ чужому чату')  # без Telegram ID
        if update.effective_message:
            await update.effective_message.reply_text(DENIED)
        return True


def parse_day(args: list[str], today: date) -> date:
    """Дата из аргументов /courts; ValueError — с текстом для пользователя."""
    if len(args) != 1:
        raise ValueError('Укажи дату: /courts 2026-12-12')
    try:
        day = date.fromisoformat(args[0].strip(EDGE_CHARS))
    except ValueError:
        raise ValueError(f'Не понял дату «{args[0]}». Формат: /courts 2026-12-12') from None
    if day < today:
        raise ValueError(f'{day:%d.%m.%Y} уже прошло')
    return day


def day_title(day: date) -> str:
    return f'{day:%d.%m} ({WEEKDAYS[day.weekday()]})'


def format_day(day: date, slots: list[Slot]) -> str:
    """Слоты дня по клубам; внутри клуба — в порядке `slots` (по времени)."""
    if not slots:
        return f'{day_title(day)}: свободных кортов нет — всё занято или запись ещё не открыта.'
    by_club: dict[str, list[Slot]] = {}
    for slot in slots:
        by_club.setdefault(slot.court.club.title, []).append(slot)
    lines = [f'{day_title(day)}, свободных слотов: {len(slots)}']
    for club, club_slots in sorted(by_club.items()):
        lines += ['', club, *(f'{slot.starts_at:%H:%M}  {slot.court.title} — {slot.price}₽' for slot in club_slots)]
    return '\n'.join(lines)


def split_message(text: str) -> list[str]:
    """Режет текст по строкам на сообщения не длиннее лимита Telegram."""
    chunks: list[str] = []
    current = ''
    for line in text.split('\n'):
        candidate = f'{current}\n{line}' if current else line
        if current and len(candidate.encode('utf-16-le')) > 2 * TELEGRAM_LIMIT:
            chunks.append(current)
            current = line
        else:
            current = candidate
    chunks.append(current)
    return chunks
