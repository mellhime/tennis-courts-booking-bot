"""Telegram-бот: свободные корты на дату. Пока отвечает только владельцу."""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import httpx
from telegram import Bot, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

from tennis_booking.bot_messages import (
    DENIED,
    FAILED,
    HELP,
    WatchAttempt,
    day_title,
    format_day,
    format_month_open,
    format_status,
    parse_day,
    split_message,
)
from tennis_booking.court_service import CourtService
from tennis_booking.responses import ApiError
from tennis_booking.storage import PendingCheck, Storage

WATCH_FROM_DAY = 20  # запись на следующий месяц открывается в 20-х числах; раньше не проверяем
WATCH_INTERVAL = timedelta(hours=1)  # проверка закрытого месяца — 80 запросов, 3–5 минут
CONNECT_RETRIES = 3  # повторы подключения к Telegram; паузы httpcore — 0, 0,5 и 1 с

log = logging.getLogger(__name__)


def telegram_request(pool_size: int) -> HTTPXRequest:
    """Запрос к Bot API, который повторяет неудачное подключение: TLS-рукопожатие с Telegram иногда обрывается.

    Повторяется только установка соединения — запрос ещё не отправлен, дублей сообщений нет. Свой transport отменяет
    limits, которые PTB передаёт httpx-клиенту, поэтому пул задан в нём; HTTP/1.1, как у PTB, — по умолчанию.
    """
    transport = httpx.AsyncHTTPTransport(retries=CONNECT_RETRIES, limits=httpx.Limits(max_connections=pool_size))
    return HTTPXRequest(connection_pool_size=pool_size, httpx_kwargs={'transport': transport})


class CourtsBot:
    def __init__(self, service: CourtService, storage: Storage, owner_chat_id: int) -> None:
        self.service = service
        self.storage = storage  # только из потока event loop: соединение sqlite3 привязано к потоку
        self.owner_chat_id = owner_chat_id
        self.last_watch: WatchAttempt | None = None
        self.api_lock = asyncio.Lock()  # см. _call_api

    def application(self, token: str) -> Application:
        app = (
            Application.builder()
            .token(token)
            .request(telegram_request(pool_size=256))  # размеры пулов — как у PTB по умолчанию
            .get_updates_request(telegram_request(pool_size=1))
            .build()
        )
        # block=False: проверка идёт минуту, и без него бот всё это время не отвечает на другие сообщения
        # Только новые сообщения: правка старого сообщения не должна повторять команду
        new = filters.UpdateType.MESSAGE
        app.add_handler(CommandHandler('courts', self.courts, filters=new, block=False))
        app.add_handler(CommandHandler('status', self.status, filters=new))
        app.add_handler(MessageHandler(new, self.help))  # /start, /help и любое другое сообщение
        app.add_error_handler(self.on_error)
        # Задачи регистрируются до запуска JobQueue, а он стартует после getMe и deleteWebhook. По умолчанию
        # APScheduler пропускает задачу, опоздавшую больше чем на 1 с, — «сразу после старта» терялось бы.
        jobs = app.job_queue
        jobs.scheduler.configure(job_defaults={'misfire_grace_time': None}, **jobs.scheduler_configuration)
        # Список до старта polling: иначе /courts из очереди Telegram попал бы и в повтор — ответ пришёл бы дважды
        jobs.run_once(self.resume_pending, when=0, data=self.storage.pending())  # в фоне — polling не ждёт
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
        today = self.service.now().date()
        month = month_to_watch(today)
        notified_at = self.storage.notified_at(month) if month else None
        text = format_status(month, notified_at, self.last_watch, watch_from=today.replace(day=WATCH_FROM_DAY))
        await update.effective_message.reply_text(text)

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
        checks = [self._resume(context.bot, check, today) for check in context.job.data]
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
        result = None
        try:
            result = await self._call_api(self.service.check_month, month)
            elapsed = time.monotonic() - started
            if result.is_open:
                log.info('Проверка %s: запись открыта за %.0f с, отправляю уведомление', label, elapsed)
                await context.bot.send_message(self.owner_chat_id, format_month_open(result))
                self.storage.mark_notified(month, self.service.now())  # после отправки: сбой между ними — повтор
                return
            log.info('Проверка %s: слотов нет за %.0f с', label, elapsed)
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=None)
        except (ApiError, OSError) as error:  # не значит, что записи нет: повторим через час
            log.warning('Проверка %s: ошибка за %.0f с: %s', label, time.monotonic() - started, error)
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=str(error))
        except Exception as error:  # и не ушедшее уведомление: /status не должен показывать прошлую проверку
            self.last_watch = WatchAttempt(
                at=self.service.now(),
                month=month,
                error=str(error) or type(error).__name__,
                first_slot=result.first_slot if result else None,
            )
            raise

    async def _check_day(self, bot: Bot, check: PendingCheck, intro: str) -> None:
        """Проверяет день и отвечает в чат. Запись о проверке удаляется, когда пользователь получил хоть какой-то ответ.

        Не в finally: при остановке бота (CancelledError) и если не ушло даже FAILED, запись остаётся и проверка
        повторится после старта. FAILED шлём здесь, а не в on_error: у повтора после старта нет update. Сбой отправки
        FAILED не пробрасываем: on_error отправил бы FAILED ещё раз, и ответ пришёл бы при оставшейся записи.
        """
        try:
            await self._answer_day(bot, check, intro)
        except Exception:
            log.error('/courts %s: необработанная ошибка', check.day, exc_info=True)
            try:
                await bot.send_message(check.chat_id, FAILED)
            except Exception:
                log.error('/courts %s: не ушёл даже ответ об ошибке, повторю после старта', check.day, exc_info=True)
                return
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
        except ValueError as error:  # дата прошла, пока проверка ждала очереди к API
            log.info('/courts %s: %s', check.day, error)
            await bot.send_message(check.chat_id, str(error))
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


def month_to_watch(today: date) -> date | None:
    """Первое число следующего месяца, если его пора проверять; None — до 20-го."""
    if today.day < WATCH_FROM_DAY:
        return None
    return (today.replace(day=28) + timedelta(days=4)).replace(day=1)
