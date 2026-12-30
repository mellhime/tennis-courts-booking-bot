"""Слежение за датами: кнопки «Следить» и «Не следить», проверка каждые полчаса и уведомление подписчиков об
освободившихся кортах."""

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from tennis_booking.bot.access import Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot.calendar_keyboard import ANY, VENUES, parse_day_button
from tennis_booking.bot_messages import (
    format_already_watching,
    format_new_slots,
    format_not_watching,
    format_unwatched,
    format_watch_added,
    format_watch_limit,
    split_message,
)
from tennis_booking.models import Slot, Venue
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet, Source
from tennis_booking.storage import Storage, WatchResult

DAY_WATCH_INTERVAL = timedelta(minutes=30)  # сколько запросов стоит круг — в docs/reservi.md и docs/lunda.md
WATCHED_DAYS_LIMIT = 3  # дат на человека, владельцу тоже: один человек не должен занять очередь к клубу
WATCH_BUTTON = rf'^watch:({VENUES}):\d{{4}}-\d{{2}}-\d{{2}}$'  # клуб и день
UNWATCH_BUTTON = r'^unwatch:\d{4}-\d{2}-\d{2}$'  # день; снимается во всех клубах

log = logging.getLogger(__name__)


def slot_key(slot: Slot) -> str:
    """Чем слот отличается от других в `seen`. Без цены и тарифа: их смена — не освободившийся корт.

    Ключи лежат в базе: с другим форматом все слоты под слежением покажутся новыми.
    """
    return f'{slot.court.club.id}/{slot.court.id}/{slot.starts_at:%Y-%m-%dT%H:%M}'


def watch_keyboard(venue: Venue | None, day: date) -> InlineKeyboardMarkup:
    """Кнопка под ответом на дату: следить за ней в клубе ответа, None — в любом."""
    data = f'watch:{venue or ANY}:{day.isoformat()}'
    return InlineKeyboardMarkup([[InlineKeyboardButton('Следить за кортами на эту дату', callback_data=data)]])


def unwatch_keyboard(days: Iterable[date]) -> InlineKeyboardMarkup:
    """Кнопки «Не следить», по одной на дату."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f'Не следить за {day:%d.%m}', callback_data=f'unwatch:{day.isoformat()}')]
            for day in days
        ]
    )


class DayWatch:
    """Слежения — в Storage: после перезапуска круг сравнивает с тем, о чём человек знал до остановки."""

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
        # Проверки после подписки, которые идут или ждут очереди: клуб и дата → чат, чьё нажатие поставило проверку
        self.remembering: dict[tuple[Venue, date], int] = {}

    async def watch_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """«Следить за кортами на эту дату»: ставит слежение, отвечает и только потом запоминает свободные слоты —
        проверка клуба не задерживает ответ.

        Отвечает в чат, а не на сообщение: старое сообщение с кнопкой Telegram может прислать недоступным.
        """
        query = update.callback_query
        await query.answer()
        # После проверки доступа и до записи слежения await не ставить: заблокированный за это время получил бы его
        if not await self.access.can_use_bot(update):
            return
        chat_id = update.effective_chat.id
        venue, day = parse_day_button(query.data)
        today = self.now().date()
        if day < today:  # кнопка в старом сообщении
            log.info('Слежение %s: кнопка, дата уже прошла', day)
            await context.bot.send_message(chat_id, str(DayPassed(day)))
            return
        self.storage.remove_past_watches(today)  # после полуночи вчерашняя дата не должна занимать место до круга
        venues = [venue] if venue else list(self.sources)
        watched = self.storage.watches(chat_id).get(day, [])
        result = self.storage.watch(chat_id, day, venues, WATCHED_DAYS_LIMIT)
        log.info('Слежение %s %s: кнопка, %s', venue or ANY, day, result.name)
        if result is WatchResult.LIMIT:
            await context.bot.send_message(chat_id, format_watch_limit(WATCHED_DAYS_LIMIT))
            return
        if result is WatchResult.EXISTS:
            await context.bot.send_message(chat_id, format_already_watching(day), reply_markup=unwatch_keyboard([day]))
            return
        text = format_watch_added(day, self.storage.watches(chat_id)[day])
        await context.bot.send_message(chat_id, text, reply_markup=unwatch_keyboard([day]))
        await asyncio.gather(*(self.remember(chat_id, added, day) for added in venues if added not in watched))

    async def unwatch_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """«Не следить за ДД.ММ»: снимает дату во всех клубах. Отвечает в чат по той же причине, что watch_button."""
        query = update.callback_query
        await query.answer()
        if not await self.access.can_use_bot(update):
            return
        chat_id = update.effective_chat.id
        day = date.fromisoformat(query.data.removeprefix('unwatch:'))
        removed = self.storage.unwatch(chat_id, day)
        log.info('Слежение %s: кнопка «Не следить», %s', day, 'снято' if removed else 'уже не следит')
        await context.bot.send_message(chat_id, format_unwatched(day) if removed else format_not_watching(day))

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

    async def remember(self, chat_id: int, venue: Venue, day: date) -> None:
        """Проверка сразу после подписки: запоминает свободные слоты новым подписчикам даты и никому не пишет. Не
        удалась или не поставлена — запомнит ближайший удачный круг.

        «Не следить» и «Следить» по кругу не должны забить очередь к клубу. Поэтому вторая проверка той же даты клуба не
        ставится, пока первая не кончилась: она запомнит слоты и тем, кто подписался после её начала. А разных дат в
        проверках одного чата — не больше WATCHED_DAYS_LIMIT, считая уже снятые.
        """
        check = (venue, day)
        if check in self.remembering:
            return
        days = {checked for (_, checked), starter in self.remembering.items() if starter == chat_id}
        if day not in days and len(days) >= WATCHED_DAYS_LIMIT:
            log.info('Слежение %s %s: проверку после подписки не ставлю, у человека их уже %d', venue, day, len(days))
            return
        self.remembering[check] = chat_id
        try:
            await self._check(venue, day)
        finally:
            del self.remembering[check]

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

        Пока сообщение уходит — другому или ему самому, — слежение могут снять и поставить заново. У нового свой `seen`:
        пустой или свежее `slots`. Поэтому строка сверяется и перед сравнением, и перед записью — иначе уже свободный
        при подписке слот показался бы освободившимся.
        """
        sent = 0
        for watcher in self.storage.watchers(venue, day):
            if self.storage.watcher(watcher.chat_id, venue, day) != watcher:
                continue
            new_slots = [slot for slot in slots if slot_key(slot) not in watcher.seen]
            if new_slots:
                if not await self._send(bot, watcher.chat_id, venue, day, new_slots):
                    continue
                sent += 1
                if self.storage.watcher(watcher.chat_id, venue, day) != watcher:
                    continue
            self._save_seen(watcher.chat_id, venue, day, slots)
        return sent

    async def _send(self, bot: Bot, chat_id: int, venue: Venue, day: date, new_slots: list[Slot]) -> bool:
        """Ушло ли уведомление целиком."""
        if not self.access.allowed(chat_id):
            log.info('Слежение %s %s: у подписчика нет доступа, слежения сняты', venue, day)
            self._unwatch_all(chat_id)
            return False
        try:
            texts = split_message(format_new_slots(venue, day, new_slots))
            for number, text in enumerate(texts, start=1):
                await bot.send_message(
                    chat_id,
                    text,
                    parse_mode=ParseMode.HTML,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                    reply_markup=unwatch_keyboard([day]) if number == len(texts) else None,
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
