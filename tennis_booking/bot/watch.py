"""Слежение за записью на следующий месяц: проверка раз в час, рассылка уведомления об открытии и `/status`."""

import logging
import time
from datetime import date, timedelta

from telegram import Bot, Update
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from tennis_booking.bot.access import Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot_messages import WatchAttempt, format_month_open, format_status
from tennis_booking.court_service import CourtService
from tennis_booking.models import MonthCheck
from tennis_booking.responses import ApiError
from tennis_booking.storage import Storage, UserStatus

WATCH_INTERVAL = timedelta(hours=1)  # проверка закрытого месяца — 80 запросов, около минуты

log = logging.getLogger(__name__)


class MonthWatch:
    def __init__(
        self, service: CourtService, storage: Storage, access: Access, api: ApiQueue, owner_chat_id: int
    ) -> None:
        self.service = service
        self.storage = storage
        self.access = access
        self.api = api
        self.owner_chat_id = owner_chat_id
        self.last_watch: WatchAttempt | None = None

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.access.can_use_bot(update):
            return
        log.info('/status')
        month = month_to_watch(self.service.now().date())
        chat_id = update.effective_chat.id
        undelivered = any(delivery.chat_id == chat_id for delivery in self.storage.undelivered(month))
        text = format_status(month, self.storage.notified_at(month), undelivered, self.last_watch)
        await update.effective_message.reply_text(text)

    async def watch_next_month(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Ищет слот в следующем месяце; когда запись открылась — один раз уведомляет каждого получателя.

        Неушедшие уведомления лежат в Storage и повторяются при следующем запуске, уже без запроса к API.
        """
        month = month_to_watch(self.service.now().date())
        if self.storage.notified_at(month) is None:
            result = await self._check_month(month)
            if not (result and result.is_open):
                return
            recipients = [self.owner_chat_id, *self.storage.active_users()]
            self.storage.mark_notified(month, self.service.now(), format_month_open(result), recipients)
        await self._deliver(context.bot, month)

    async def _check_month(self, month: date) -> MonthCheck | None:
        """Проверка месяца с записью результата для /status; None — ошибка API, повтор через час."""
        label = f'{month:%Y-%m}'
        log.info('Проверка %s: начинаю', label)
        started = time.monotonic()
        try:
            result = await self.api.call(self.service.check_month, month)
        except (ApiError, OSError) as error:  # не значит, что записи нет: повторим через час
            log.warning('Проверка %s: ошибка за %.0f с: %s', label, time.monotonic() - started, error)
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=str(error))
            return None
        except Exception as error:  # /status не должен показывать прошлую проверку
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=str(error) or type(error).__name__)
            raise
        elapsed = time.monotonic() - started
        if result.is_open:
            log.info('Проверка %s: запись открыта за %.0f с', label, elapsed)
        else:
            log.info('Проверка %s: слотов нет за %.0f с', label, elapsed)
            self.last_watch = WatchAttempt(at=self.service.now(), month=month, error=None)
        return result

    async def _deliver(self, bot: Bot, month: date) -> None:
        """Отправляет неушедшие уведомления о `month`. Сбой у одного получателя не мешает остальным."""
        deliveries = self.storage.undelivered(month)
        sent = 0
        for delivery in deliveries:
            try:
                await bot.send_message(delivery.chat_id, delivery.message)
                sent += 1
            except Forbidden:  # получатель заблокировал бота — повтор не поможет
                log.info('Уведомление о %s: получатель заблокировал бота', f'{month:%Y-%m}')
                self.storage.set_user_status(delivery.chat_id, UserStatus.LEFT)
            except TelegramError as error:
                log.warning('Уведомление о %s не ушло, повторю через час: %s', f'{month:%Y-%m}', error)
                continue
            self.storage.mark_delivered(month, delivery.chat_id)
        if deliveries:
            log.info('Уведомление о %s: отправлено %d из %d', f'{month:%Y-%m}', sent, len(deliveries))


def month_to_watch(today: date) -> date:
    """Первое число следующего месяца. Следим с 1-го числа: январь 2027 открыли 11.12, а не в 20-х, как ждали."""
    return (today.replace(day=28) + timedelta(days=4)).replace(day=1)
