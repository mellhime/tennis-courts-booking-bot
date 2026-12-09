"""Telegram-бот: свободные корты на дату. Пока отвечает только владельцу."""

import asyncio
import logging
import string
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from telegram import Bot, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from tennis_booking.court_service import CourtService
from tennis_booking.models import MonthCheck, Slot
from tennis_booking.responses import ApiError
from tennis_booking.storage import PendingCheck, Storage

TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов
WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
HELP = (
    'Свободные корты ТЦ «Спартак» по тарифу «до N человек». С 20-го числа раз в час проверяю следующий месяц '
    'и пишу, когда открылась запись.\n\n'
    '/courts ГГГГ-ММ-ДД — свободные корты на дату, например /courts 2026-12-12. Ответ — примерно через минуту.\n'
    '/status — слежу ли за записью на следующий месяц и чем кончилась последняя проверка.\n'
    '/help — эта справка.'
)
DENIED = 'Бот пока закрытый.'
FAILED = 'Что-то сломалось, попробуй ещё раз.'
EDGE_CHARS = string.punctuation + '«»“”„'  # случайные точки, запятые и кавычки вокруг даты
WATCH_FROM_DAY = 20  # запись на следующий месяц открывается в 20-х числах; раньше не проверяем
WATCH_INTERVAL = timedelta(hours=1)  # проверка закрытого месяца — 80 запросов, 3–5 минут

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WatchAttempt:
    """Последняя проверка месяца, для /status; живёт в памяти — после рестарта первая проверка идёт сразу."""

    at: datetime
    month: date
    error: str | None  # None — проверка прошла, слотов нет (открытый месяц виден по уведомлению в Storage)


class CourtsBot:
    def __init__(self, service: CourtService, storage: Storage, owner_chat_id: int) -> None:
        self.service = service
        self.storage = storage  # только из потока event loop: соединение sqlite3 привязано к потоку
        self.owner_chat_id = owner_chat_id
        self.last_watch: WatchAttempt | None = None
        self.api_lock = asyncio.Lock()  # см. _call_api

    def application(self, token: str) -> Application:
        app = Application.builder().token(token).build()
        # block=False: проверка идёт минуту, и без него бот всё это время не отвечает на другие сообщения
        app.add_handler(CommandHandler('courts', self.courts, block=False))
        app.add_handler(CommandHandler('status', self.status))
        app.add_handler(MessageHandler(filters.ALL, self.help))  # /start, /help и любое другое сообщение
        app.add_error_handler(self.on_error)
        # Задачи регистрируются до запуска JobQueue, а он стартует после getMe и deleteWebhook. По умолчанию
        # APScheduler пропускает задачу, опоздавшую больше чем на 1 с, — «сразу после старта» терялось бы.
        jobs = app.job_queue
        jobs.scheduler.configure(job_defaults={'misfire_grace_time': None}, **jobs.scheduler_configuration)
        jobs.run_once(self.resume_pending, when=0)  # в фоне — polling не ждёт
        # Не first=0: интервал отсчитывается от регистрации, и первый запуск ушёл бы на час
        jobs.run_repeating(
            self.watch_next_month, interval=WATCH_INTERVAL, job_kwargs={'next_run_time': datetime.now(UTC)}
        )
        return app

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._deny_stranger(update):
            return
        log.info('/help')
        await update.effective_message.reply_text(HELP)

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._deny_stranger(update):
            return
        log.info('/status')
        now = self.service.now()
        month = month_to_watch(now.date())
        notified_at = self.storage.notified_at(month) if month else None
        await update.effective_message.reply_text(format_status(now.date(), month, notified_at, self.last_watch))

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

        check = self.storage.add_pending(update.effective_chat.id, day)
        await self._check_day(context.bot, check, f'Проверяю {day_title(day)}, это около минуты…')

    async def resume_pending(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """При старте: проверки, прерванные остановкой бота, запускаются заново, чтобы ответ не потерялся молча.

        Сбой одной проверки не останавливает остальные. Её запись остаётся, и проверка повторится при следующем старте.
        """
        today = self.service.now().date()
        checks = [self._resume(context.bot, check, today) for check in self.storage.pending()]
        for result in await asyncio.gather(*checks, return_exceptions=True):
            if isinstance(result, BaseException):
                log.error('Повтор проверки после старта не удался', exc_info=result)

    async def _resume(self, bot: Bot, check: PendingCheck, today: date) -> None:
        if check.day >= today:
            log.info('/courts %s: прервана, повторяю', check.day)
            await self._check_day(bot, check, f'Бот перезапускался, повторяю проверку на {day_title(check.day)}…')
            return
        log.info('/courts %s: прервана, дата уже прошла', check.day)
        await bot.send_message(
            check.chat_id, f'Бот перезапускался, проверка на {day_title(check.day)} не завершилась, а дата уже прошла.'
        )
        self.storage.remove_pending(check)

    async def watch_next_month(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Ищет слот в следующем месяце и один раз сообщает владельцу, что запись открылась."""
        month = month_to_watch(self.service.now().date())
        if month is None or self.storage.notified_at(month):
            return
        label = f'{month:%Y-%m}'
        log.info('Проверка %s: начинаю', label)
        started = time.monotonic()
        try:
            result = await self._call_api(self.service.check_month, month)
        except (ApiError, OSError) as error:  # не значит, что записи нет: повторим через час
            log.warning('Проверка %s: ошибка за %.0f с: %s', label, time.monotonic() - started, error)
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=str(error))
            return
        elapsed = time.monotonic() - started
        if not result.is_open:
            log.info('Проверка %s: слотов нет за %.0f с', label, elapsed)
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=None)
            return
        log.info('Проверка %s: запись открыта за %.0f с, отправляю уведомление', label, elapsed)
        await context.bot.send_message(self.owner_chat_id, format_month_open(result))
        self.storage.mark_notified(month, self.service.now())  # после отправки: сбой между ними повторит, а не потеряет

    async def _check_day(self, bot: Bot, check: PendingCheck, intro: str) -> None:
        """Проверяет день и отвечает в чат. Запись о проверке удаляется, когда пользователь получил хоть какой-то ответ.

        Не в finally: при остановке бота (CancelledError) и если не ушло даже FAILED, запись остаётся и проверка
        повторится после старта. FAILED шлём здесь, а не в on_error: у повтора после старта нет update.
        """
        try:
            await self._answer_day(bot, check, intro)
        except Exception:
            log.error('/courts %s: необработанная ошибка', check.day, exc_info=True)
            await bot.send_message(check.chat_id, FAILED)
        self.storage.remove_pending(check)

    async def _answer_day(self, bot: Bot, check: PendingCheck, intro: str) -> None:
        await bot.send_message(check.chat_id, intro)
        log.info('/courts %s: проверяю', check.day)
        started = time.monotonic()
        try:
            slots = await self._call_api(self.service.slots_on, check.day)
        except (ApiError, OSError) as error:
            log.warning('/courts %s: ошибка за %.0f с: %s', check.day, time.monotonic() - started, error)
            await bot.send_message(check.chat_id, f'Не удалось получить расписание: {error}\nПопробуй позже.')
        else:
            log.info('/courts %s: %d слотов за %.0f с', check.day, len(slots), time.monotonic() - started)
            for chunk in split_message(format_day(check.day, slots)):
                await bot.send_message(check.chat_id, chunk)

    async def _call_api[T](self, method: Callable[[date], T], arg: date) -> T:
        """Единственный путь к API: по одной проверке за раз, в потоке — клиент синхронный и блокировал бы бота."""
        async with self.api_lock:
            return await asyncio.to_thread(method, arg)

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


def month_to_watch(today: date) -> date | None:
    """Первое число следующего месяца, если его пора проверять; None — до 20-го."""
    if today.day < WATCH_FROM_DAY:
        return None
    return (today.replace(day=28) + timedelta(days=4)).replace(day=1)


def format_status(today: date, month: date | None, notified_at: datetime | None, last: WatchAttempt | None) -> str:
    """Ответ /status: `month` — что проверяется (`month_to_watch`), `last` — последняя проверка этого процесса."""
    if month is None:
        return f'Следующий месяц начну проверять {today.replace(day=WATCH_FROM_DAY):%d.%m}.'
    if notified_at:
        return f'Запись на {month:%m.%Y} открыта, уведомление отправлено {notified_at:%d.%m %H:%M}.'
    lines = [f'Слежу за записью на {month:%m.%Y}, проверяю раз в час.']
    if last is None or last.month != month:
        lines.append('Проверка идёт, результата ещё нет.')
    elif last.error:
        lines.append(f'Последняя проверка {last.at:%d.%m %H:%M} не удалась: {last.error}')
    else:
        lines.append(f'Последняя проверка {last.at:%d.%m %H:%M}: свободных слотов нет.')
    return '\n'.join(lines)


def format_month_open(result: MonthCheck) -> str:
    slot = result.first_slot
    return (
        f'Открылась запись на {result.month:%m.%Y}.\n'
        f'Первый найденный свободный слот: {day_title(slot.starts_at.date())} {slot.starts_at:%H:%M}, '
        f'{slot.court.club.title}, {slot.court.title} — {slot.price}₽\n'
        f'Все слоты на этот день: /courts {slot.starts_at:%Y-%m-%d}'
    )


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
