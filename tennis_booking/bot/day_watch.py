"""Слежение за датами: проверка каждые полчаса и уведомление подписчиков об освободившихся кортах."""

import logging
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta

from telegram import Bot, LinkPreviewOptions
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from tennis_booking.bot.access import Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot_messages import format_new_slots, split_message
from tennis_booking.models import Slot, Venue
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet, Source
from tennis_booking.storage import Storage

DAY_WATCH_INTERVAL = timedelta(minutes=30)  # сколько запросов стоит круг — в docs/reservi.md и docs/lunda.md

log = logging.getLogger(__name__)


def slot_key(slot: Slot) -> str:
    """Чем слот отличается от других в `seen`. Без цены и тарифа: их смена — не освободившийся корт.

    Ключи лежат в базе: с другим форматом все слоты под слежением покажутся новыми.
    """
    return f'{slot.court.club.id}/{slot.court.id}/{slot.starts_at:%Y-%m-%dT%H:%M}'


class DayWatch:
    """Всё состояние — в Storage: после перезапуска круг сравнивает с тем, о чём человек знал до остановки."""

    def __init__(
        self,
        sources: dict[Venue, tuple[Source, ApiQueue]],
        now: Callable[[], datetime],
        storage: Storage,
        access: Access,
    ) -> None:
        self.sources = sources  # площадка → источник и его очередь к API, общая с /courts
        self.now = now
        self.storage = storage
        self.access = access

    async def watch_days(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Задача на клуб `context.job.data`: круг по датам клуба под слежением. Дата — один вызов источника, сколько бы
        человек за ней ни следило."""
        venue = context.job.data
        started = time.monotonic()
        self.storage.remove_past_watches(self.now().date())
        days = self.storage.watched_days(venue)
        sent = 0
        for day in days:
            slots = await self._check(venue, day)
            if slots is None:
                continue
            try:
                sent += await self._notify(context.bot, venue, day, slots)
            except Exception:  # остальные даты проверяем как обычно
                log.error('Слежение %s %s: необработанная ошибка', venue, day, exc_info=True)
        elapsed = time.monotonic() - started
        log.info('Слежение %s: дат %d, уведомлений отправлено %d, за %.0f с', venue, len(days), sent, elapsed)

    async def remember(self, venue: Venue, day: date) -> None:
        """Проверка сразу после подписки: запоминает свободные слоты новым подписчикам даты и никому не пишет. Не
        удалась — запомнит ближайший удачный круг."""
        await self._check(venue, day)

    async def _check(self, venue: Venue, day: date) -> list[Slot] | None:
        """Свободные слоты даты; тем, у кого `seen` ещё пуст (NULL), сразу их запоминает.

        None — слоты узнать не удалось или день прошёл. Сбой — не «всё занято»: иначе после него все слоты показались бы
        освободившимися.
        """
        source, api = self.sources[venue]
        try:
            slots = await api.call(source.slots_on, day)
        except NotOpenYet:  # запись откроется — все слоты дня будут новыми
            slots = []
        except DayPassed:
            self.storage.remove_past_watches(day + timedelta(days=1))
            return None
        except (ApiError, OSError) as error:
            log.warning('Слежение %s %s: ошибка: %s: %s', venue, day, type(error).__name__, error)
            return None
        except Exception:
            log.error('Слежение %s %s: необработанная ошибка', venue, day, exc_info=True)
            return None
        for watcher in self.storage.watchers(venue, day):
            if watcher.seen is None:
                self._save_seen(watcher.chat_id, venue, day, slots)
        return slots

    async def _notify(self, bot: Bot, venue: Venue, day: date, slots: list[Slot]) -> int:
        """Пишет каждому подписчику о слотах, которых нет в его `seen`; возвращает, сколько уведомлений ушло.

        Пока уведомление не ушло, `seen` прежний: следующий круг напишет о тех слотах, которые ещё свободны.
        """
        sent = 0
        for watcher in self.storage.watchers(venue, day):
            new_slots = [slot for slot in slots if slot_key(slot) not in watcher.seen]
            if new_slots:
                if not await self._send(bot, watcher.chat_id, venue, day, new_slots):
                    continue
                sent += 1
            self._save_seen(watcher.chat_id, venue, day, slots)
        return sent

    async def _send(self, bot: Bot, chat_id: int, venue: Venue, day: date, new_slots: list[Slot]) -> bool:
        """Ушло ли уведомление целиком."""
        if not self.storage.is_watching(chat_id, venue, day):  # снято, пока уведомление уходило другим
            return False
        if not self.access.allowed(chat_id):
            log.info('Слежение %s %s: у подписчика нет доступа, слежения сняты', venue, day)
            self._unwatch_all(chat_id)
            return False
        try:
            for text in split_message(format_new_slots(venue, day, new_slots)):
                await bot.send_message(
                    chat_id,
                    text,
                    parse_mode=ParseMode.HTML,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
        except Forbidden:
            log.info('Слежение %s %s: подписчик заблокировал бота', venue, day)
            self.storage.mark_left(chat_id)
            self._unwatch_all(chat_id)  # владельца нет в users, и mark_left его слежения не снимает
            return False
        except TelegramError as error:
            log.warning('Слежение %s %s: уведомление не ушло, повторю в следующем круге: %s', venue, day, error)
            return False
        return True

    def _save_seen(self, chat_id: int, venue: Venue, day: date, slots: list[Slot]) -> None:
        self.storage.save_seen(chat_id, venue, day, {slot_key(slot) for slot in slots})

    def _unwatch_all(self, chat_id: int) -> None:
        for day in self.storage.watches(chat_id):
            self.storage.unwatch(chat_id, day)
