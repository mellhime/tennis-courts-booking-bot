"""Telegram-бот: свободные корты на дату и уведомление об открытии записи. Открыт всем, в личных чатах.

Здесь — сборка: подключение к Telegram, обработчики, фоновые задачи и ошибки; сами команды — в соседних модулях.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
from telegram import Update
from telegram.error import BadRequest, NetworkError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

from tennis_booking.bot.access import USER_BUTTON, USERS_PAGE_BUTTON, Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot.calendar_keyboard import DAY_BUTTON, MONTH_BUTTON, NOOP, PICK_BUTTON
from tennis_booking.bot.courts import DayChecks
from tennis_booking.bot.day_watch import DAY_WATCH_INTERVAL, UNWATCH_BUTTON, WATCH_BUTTON, DayWatch
from tennis_booking.bot.menu import CLUB_BUTTONS, STATUS
from tennis_booking.bot.watch import WATCH_INTERVAL, MonthWatch
from tennis_booking.bot_messages import FAILED
from tennis_booking.dates import moscow_now
from tennis_booking.models import Venue
from tennis_booking.sources import Source
from tennis_booking.sources.reservi.source import ReserviSource
from tennis_booking.storage import Storage

CONNECT_RETRIES = 3  # повторы подключения к Telegram; паузы httpcore — 0, 0,5 и 1 с

log = logging.getLogger(__name__)


def telegram_request(pool_size: int) -> HTTPXRequest:
    """Запрос к Bot API, который повторяет неудачное подключение: TLS-рукопожатие с Telegram иногда обрывается.

    Повторяется только установка соединения — запрос ещё не отправлен, дублей сообщений нет. Свой transport отменяет
    limits, которые PTB передаёт httpx-клиенту, поэтому пул задан в нём; HTTP/1.1, как у PTB, — по умолчанию.
    """
    transport = httpx.AsyncHTTPTransport(retries=CONNECT_RETRIES, limits=httpx.Limits(max_connections=pool_size))
    return HTTPXRequest(connection_pool_size=pool_size, httpx_kwargs={'transport': transport})


async def answer_quietly(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Нажатие на то, что в календаре не нажимается: только снять «часики» с кнопки."""
    await update.callback_query.answer()


class CourtsBot:
    def __init__(
        self,
        reservi: ReserviSource,
        lunda: Source,
        storage: Storage,
        owner_chat_id: int,
        now: Callable[[], datetime] = moscow_now,
    ) -> None:
        self.storage = storage  # только из потока event loop: соединение sqlite3 привязано к потоку
        # Очередь на источник: проверки дня, месяца и дат под слежением не идут к reservi одновременно, а Lunda отвечает
        # за секунды и не ждёт полуминутной проверки «Спартака»
        reservi_api = ApiQueue()
        self.access = Access(now, storage, owner_chat_id)
        sources = {Venue.SPARTAK: (reservi, reservi_api), Venue.LUNDA: (lunda, ApiQueue())}
        self.day_checks = DayChecks(sources, now, storage, self.access)
        self.day_watch = DayWatch(sources, now, storage, self.access)
        self.watch = MonthWatch(reservi, lunda, now, storage, self.access, reservi_api)

    def application(self, token: str) -> Application:
        app = (
            Application.builder()
            .token(token)
            .request(telegram_request(pool_size=256))  # размеры пулов — как у PTB по умолчанию
            .get_updates_request(telegram_request(pool_size=1))
            .build()
        )
        # block=False: проверка идёт десятки секунд, и без него бот всё это время не отвечает на другие сообщения
        # Только новые сообщения: правка старого сообщения не должна повторять команду. Только личные чаты: доступ
        # и ответы привязаны к chat_id, а в группе он общий
        new = filters.UpdateType.MESSAGE & filters.ChatType.PRIVATE
        app.add_handler(CommandHandler('courts', self.day_checks.courts, filters=new, block=False))
        app.add_handler(CommandHandler('status', self.watch.status, filters=new))
        # Кнопки внизу: текст кнопки — как команда. Календарь Lunda ждёт её API — тоже не блокирует бота
        clubs = new & filters.Text(list(CLUB_BUTTONS))
        app.add_handler(MessageHandler(clubs, self.day_checks.club_button, block=False))
        app.add_handler(MessageHandler(new & filters.Text([STATUS]), self.watch.status))
        app.add_handler(CommandHandler('start', self.access.start, filters=new))
        # Не владельцу /users — как любое другое сообщение: справка
        app.add_handler(
            CommandHandler('users', self.access.users, filters=new & filters.Chat(self.access.owner_chat_id))
        )
        app.add_handler(CallbackQueryHandler(self.access.user_button, pattern=USER_BUTTON))
        app.add_handler(CallbackQueryHandler(self.access.users_page_button, pattern=USERS_PAGE_BUTTON))
        app.add_handler(CallbackQueryHandler(self.day_checks.month_button, pattern=MONTH_BUTTON))
        app.add_handler(CallbackQueryHandler(self.day_checks.day_button, pattern=DAY_BUTTON, block=False))
        app.add_handler(CallbackQueryHandler(self.day_checks.pick_button, pattern=PICK_BUTTON, block=False))
        app.add_handler(CallbackQueryHandler(self.day_watch.watch_button, pattern=WATCH_BUTTON, block=False))
        app.add_handler(CallbackQueryHandler(self.day_watch.unwatch_button, pattern=UNWATCH_BUTTON))
        app.add_handler(CallbackQueryHandler(answer_quietly, pattern=f'^{NOOP}$'))
        app.add_handler(MessageHandler(new, self.access.help))  # /help и любое другое сообщение
        app.add_error_handler(self.on_error)
        # Задачи регистрируются до запуска JobQueue, а он стартует после getMe и deleteWebhook. По умолчанию
        # APScheduler пропускает задачу, опоздавшую больше чем на 1 с, — «сразу после старта» терялось бы.
        jobs = app.job_queue
        jobs.scheduler.configure(job_defaults={'misfire_grace_time': None}, **jobs.scheduler_configuration)
        # Список до старта polling: иначе /courts из очереди Telegram попал бы и в повтор — ответ пришёл бы дважды
        jobs.run_once(self.day_checks.resume_pending, when=0, data=self.storage.pending())  # в фоне — polling не ждёт
        # Не first=0: интервал отсчитывается от регистрации, и первый запуск ушёл бы на целый интервал
        watches = ((self.watch.watch_next_month, WATCH_INTERVAL), (self.day_watch.watch_days, DAY_WATCH_INTERVAL))
        for watch, interval in watches:
            for venue in Venue:
                jobs.run_repeating(
                    watch,
                    interval=interval,
                    data=venue,
                    name=f'{watch.__name__} {venue}',
                    job_kwargs={'next_run_time': datetime.now(UTC)},
                )
        return app

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Необработанное исключение: в лог с трейсбеком, пользователю — что запрос не выполнен.

        Временный сбой Telegram при получении обновлений — одна строка WARNING: PTB повторяет запрос сам. У такой
        ошибки нет ни update, ни задачи; BadRequest — подкласс NetworkError, но не временный сбой.
        """
        error = context.error
        polling = update is None and context.job is None
        if polling and isinstance(error, NetworkError) and not isinstance(error, BadRequest):
            log.warning('Telegram не ответил на получение обновлений, библиотека повторит: %s', error)
            return
        log.error('Необработанная ошибка в обработчике', exc_info=error)
        message = getattr(update, 'effective_message', None)
        if message:
            await message.reply_text(FAILED)
