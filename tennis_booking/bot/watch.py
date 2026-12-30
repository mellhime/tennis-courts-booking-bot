"""Слежение за записью на следующий месяц в каждом клубе: проверка раз в час, рассылка уведомления об открытии,
сообщение владельцу о сбоях подряд и `/status`."""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from telegram import Bot, Update
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from tennis_booking.bot.access import Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot.calendar_keyboard import pick_date_keyboard
from tennis_booking.bot.day_watch import unwatch_keyboard
from tennis_booking.bot_messages import (
    ClubWatch,
    WatchAttempt,
    error_details,
    format_checks_failing,
    format_checks_recovered,
    format_lunda_open,
    format_month_open,
    format_status,
)
from tennis_booking.dates import next_month
from tennis_booking.models import Venue
from tennis_booking.sources import ApiError, Source
from tennis_booking.sources.reservi.source import ReserviSource
from tennis_booking.storage import Storage

# Закрытый месяц «Спартака» — 80 запросов, около минуты; у Lunda — один запрос maxDate
WATCH_INTERVAL = timedelta(hours=1)
FAILURES_TO_REPORT = 3  # сбоев подряд до сообщения владельцу: при WATCH_INTERVAL — через 2 часа после первого

log = logging.getLogger(__name__)


@dataclass
class FailureStreak:
    """Проверки клуба, не прошедшие подряд; живёт в памяти — после рестарта счёт с нуля."""

    since: datetime  # когда не прошла первая
    count: int = 0
    reported: bool = False  # сообщение о сбоях ушло владельцу


class MonthWatch:
    def __init__(
        self,
        reservi: ReserviSource,
        lunda: Source,
        now: Callable[[], datetime],
        storage: Storage,
        access: Access,
        api: ApiQueue,
    ) -> None:
        self.reservi = reservi
        self.lunda = lunda
        self.now = now
        self.storage = storage
        self.access = access
        self.api = api  # очередь reservi, общая с проверками дня
        self.last_watch: dict[Venue, WatchAttempt] = {}
        self.failures: dict[Venue, FailureStreak] = {}  # нет клуба — последняя проверка прошла или её не было

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.access.can_use_bot(update):
            return
        log.info('/status')
        today = self.now().date()
        month = month_to_watch(today)
        chat_id = update.effective_chat.id
        self.storage.remove_past_watches(today)  # после полуночи вчерашней даты в списке быть не должно и до круга
        watches = self.storage.watches(chat_id)
        clubs = [
            ClubWatch(
                venue=venue,
                notified_at=self.storage.notified_at(venue, month),
                undelivered=any(delivery.chat_id == chat_id for delivery in self.storage.undelivered(venue, month)),
                last=self.last_watch.get(venue),
            )
            for venue in Venue
        ]
        details = chat_id == self.access.owner_chat_id
        await update.effective_message.reply_text(
            format_status(month, clubs, details, watches), reply_markup=unwatch_keyboard(watches) if watches else None
        )

    async def watch_next_month(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Задача на клуб `context.job.data`: когда запись на следующий месяц открылась — один раз уведомляет каждого
        получателя. У каждого клуба своя задача: долгая или упавшая проверка «Спартака» не задерживает Lunda.

        Неушедшие уведомления лежат в Storage и повторяются при следующем запуске, уже без запроса к API.
        """
        venue = context.job.data
        month = month_to_watch(self.now().date())
        if self.storage.notified_at(venue, month) is None:
            message = await self._check_month(context.bot, venue, month)
            if message is None:
                return
            self.storage.mark_notified(venue, month, self.now(), message, self.access.recipients())
        await self._deliver(context.bot, venue, month)

    async def _check_month(self, bot: Bot, venue: Venue, month: date) -> str | None:
        """Проверка месяца с записью результата для /status и сообщением владельцу о сбоях подряд. Уведомление, если
        запись открыта; None — не открыта или ошибка API, повтор через час."""
        label = f'{month:%Y-%m} {venue}'
        log.info('Проверка %s: начинаю', label)
        started = time.monotonic()
        try:
            message = await self._opened(venue, month)
        except (ApiError, OSError) as error:  # не значит, что записи нет: повторим через час
            elapsed = time.monotonic() - started
            log.warning('Проверка %s: ошибка за %.0f с: %s: %s', label, elapsed, type(error).__name__, error)
            await self._check_failed(bot, venue, month, error)
            return None
        except Exception as error:  # /status не должен показывать прошлую проверку
            await self._check_failed(bot, venue, month, error)
            raise
        elapsed = time.monotonic() - started
        if message:
            log.info('Проверка %s: запись открыта за %.0f с', label, elapsed)
        else:
            log.info('Проверка %s: запись не открыта за %.0f с', label, elapsed)
            self.last_watch[venue] = WatchAttempt(at=self.now(), month=month, error=None)
        streak = self.failures.pop(venue, None)
        if streak and streak.reported:
            await self._tell_owner(bot, venue, format_checks_recovered(venue))
        return message

    async def _check_failed(self, bot: Bot, venue: Venue, month: date, error: Exception) -> None:
        """Запоминает сбой для /status и на FAILURES_TO_REPORT-м подряд пишет владельцу — один раз, пока клуб не
        ответит. Если сообщение не ушло, его повторит следующий сбой."""
        at, details = self.now(), error_details(error)
        self.last_watch[venue] = WatchAttempt(at=at, month=month, error=details)
        streak = self.failures.setdefault(venue, FailureStreak(since=at))
        streak.count += 1
        if streak.count >= FAILURES_TO_REPORT and not streak.reported:
            text = format_checks_failing(venue, streak.since, streak.count, details)
            streak.reported = await self._tell_owner(bot, venue, text)

    async def _tell_owner(self, bot: Bot, venue: Venue, text: str) -> bool:
        """Ушло ли сообщение. Сбой Telegram — только в лог: он не должен помешать проверке и рассылке."""
        try:
            await bot.send_message(self.access.owner_chat_id, text)
        except TelegramError as error:
            log.warning('Сообщение владельцу о проверках %s не ушло: %s', venue, error)
            return False
        return True

    async def _opened(self, venue: Venue, month: date) -> str | None:
        """Уведомление об открытии `month` в клубе; None — не открыт. «Спартак» открыт, когда в месяце нашёлся
        свободный слот; Lunda — когда её последний день записи (`maxDate`) уже в этом месяце."""
        if venue is Venue.SPARTAK:
            result = await self.api.call(self.reservi.check_month, month)
            return format_month_open(result) if result.is_open else None
        last_day = await asyncio.to_thread(self.lunda.last_day)  # один быстрый запрос — мимо очереди, как календарь
        return format_lunda_open(month, last_day) if last_day >= month else None

    async def _deliver(self, bot: Bot, venue: Venue, month: date) -> None:
        """Отправляет неушедшие уведомления о `month` клуба с кнопкой «Выбрать дату». Сбой у одного получателя не мешает
        остальным."""
        label = f'{month:%Y-%m} {venue}'
        keyboard = pick_date_keyboard(venue, month)
        deliveries = self.storage.undelivered(venue, month)
        sent = 0
        for delivery in deliveries:
            try:
                await bot.send_message(delivery.chat_id, delivery.message, reply_markup=keyboard)
                sent += 1
            except Forbidden:  # получатель заблокировал бота — повтор не поможет
                log.info('Уведомление о %s: получатель заблокировал бота', label)
                self.storage.mark_left(delivery.chat_id)
            except TelegramError as error:
                log.warning('Уведомление о %s не ушло, повторю через час: %s', label, error)
                continue
            self.storage.mark_delivered(venue, month, delivery.chat_id)
        if deliveries:
            log.info('Уведомление о %s: отправлено %d из %d', label, sent, len(deliveries))


def month_to_watch(today: date) -> date:
    """Первое число следующего месяца. Следим с 1-го числа: день, когда откроют запись, заранее не известен."""
    return next_month(today)
