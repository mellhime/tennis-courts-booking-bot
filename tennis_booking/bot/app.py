"""Telegram-бот: свободные корты на дату и уведомление об открытии записи. Открыт всем, в личных чатах.

Здесь — сборка: подключение к Telegram, обработчики, фоновые задачи и ошибки; сами команды — в соседних модулях.
"""

import logging
from datetime import UTC, datetime

import httpx
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

from tennis_booking.bot.access import USER_BUTTON, Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot.courts import DayChecks
from tennis_booking.bot.watch import WATCH_INTERVAL, MonthWatch
from tennis_booking.bot_messages import FAILED
from tennis_booking.court_service import CourtService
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


class CourtsBot:
    def __init__(self, service: CourtService, storage: Storage, owner_chat_id: int) -> None:
        self.storage = storage  # только из потока event loop: соединение sqlite3 привязано к потоку
        self.owner_chat_id = owner_chat_id
        api = ApiQueue()  # одна на всех: проверки дня и месяца не идут к API одновременно
        self.access = Access(service, storage, owner_chat_id)
        self.day_checks = DayChecks(service, storage, self.access, api)
        self.watch = MonthWatch(service, storage, self.access, api, owner_chat_id)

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
        app.add_handler(CommandHandler('start', self.access.start, filters=new))
        # Не владельцу /users — как любое другое сообщение: справка
        app.add_handler(CommandHandler('users', self.access.users, filters=new & filters.Chat(self.owner_chat_id)))
        app.add_handler(CallbackQueryHandler(self.access.user_button, pattern=USER_BUTTON))
        app.add_handler(MessageHandler(new, self.access.help))  # /help и любое другое сообщение
        app.add_error_handler(self.on_error)
        # Задачи регистрируются до запуска JobQueue, а он стартует после getMe и deleteWebhook. По умолчанию
        # APScheduler пропускает задачу, опоздавшую больше чем на 1 с, — «сразу после старта» терялось бы.
        jobs = app.job_queue
        jobs.scheduler.configure(job_defaults={'misfire_grace_time': None}, **jobs.scheduler_configuration)
        # Список до старта polling: иначе /courts из очереди Telegram попал бы и в повтор — ответ пришёл бы дважды
        jobs.run_once(self.day_checks.resume_pending, when=0, data=self.storage.pending())  # в фоне — polling не ждёт
        # Не first=0: интервал отсчитывается от регистрации, и первый запуск ушёл бы на час
        jobs.run_repeating(
            self.watch.watch_next_month, interval=WATCH_INTERVAL, job_kwargs={'next_run_time': datetime.now(UTC)}
        )
        return app

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Необработанное исключение в обработчике: в лог с трейсбеком, пользователю — что запрос не выполнен."""
        log.error('Необработанная ошибка в обработчике', exc_info=context.error)
        message = getattr(update, 'effective_message', None)
        if message:
            await message.reply_text(FAILED)
