"""`/courts`: свободные корты одного или всех клубов на дату и повтор проверок, прерванных остановкой бота."""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import date, datetime

from telegram import Bot, Update
from telegram.error import Forbidden
from telegram.ext import ContextTypes

from tennis_booking.bot.access import Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot_messages import (
    FAILED,
    INTERNAL_ERROR,
    VenueDay,
    day_title,
    format_day,
    parse_courts,
    split_message,
)
from tennis_booking.models import Venue
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet, Source
from tennis_booking.storage import PendingCheck, Storage

log = logging.getLogger(__name__)


class DayChecks:
    def __init__(
        self,
        sources: dict[Venue, tuple[Source, ApiQueue]],
        now: Callable[[], datetime],
        storage: Storage,
        access: Access,
    ) -> None:
        self.sources = sources  # площадка → источник и его очередь к API; порядок — порядок разделов ответа
        self.now = now
        self.storage = storage
        self.access = access
        # Чат → дата его идущей /courts: одна проверка на пользователя, чтобы один человек не занял очередь к API.
        # В памяти, а не pending_checks: запись там переживает сбой отправки и заперла бы /courts до рестарта
        self.running: dict[int, date] = {}

    async def courts(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.access.can_use_bot(update):
            return
        message = update.effective_message
        try:
            venue, day = parse_courts(context.args, today=self.now().date())
        except ValueError as error:
            log.info('/courts %s: %s', ' '.join(context.args), error)
            await message.reply_text(str(error))
            return

        chat_id = update.effective_chat.id
        if chat_id in self.running:  # от проверки до записи в running нет await — вторая /courts не проскочит
            log.info('/courts %s: отказ, идёт проверка %s', day, self.running[chat_id])
            await message.reply_text(f'Ещё проверяю {day_title(self.running[chat_id])}, дождись ответа.')
            return
        self.running[chat_id] = day
        try:
            check = self.storage.add_pending(chat_id, day, venue)
            await self._check_day(context.bot, check, f'Проверяю {day_title(day)}, это до полуминуты…')
        finally:
            del self.running[chat_id]

    async def resume_pending(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """При старте: проверки, прерванные остановкой бота, запускаются заново, чтобы ответ не потерялся молча.

        Сбой одной проверки не останавливает остальные. Её запись остаётся, и проверка повторится при следующем старте.
        """
        today = self.now().date()
        checks = [self._resume(context.bot, check, today) for check in context.job.data]
        for result in await asyncio.gather(*checks, return_exceptions=True):
            if isinstance(result, BaseException):
                log.error('Повтор проверки после старта не удался', exc_info=result)

    async def _resume(self, bot: Bot, check: PendingCheck, today: date) -> None:
        if not self.access.allowed(check.chat_id):  # заблокирован, пока бот стоял: ему ничего не пишем
            log.info('/courts %s: прервана, у пользователя больше нет доступа', check.day)
            self.storage.remove_pending(check)
            return
        if check.day >= today:
            log.info('/courts %s: прервана, повторяю', check.day)
            await self._check_day(bot, check, f'Бот перезапускался, повторяю проверку на {day_title(check.day)}…')
            return
        log.info('/courts %s: прервана, дата уже прошла', check.day)
        await bot.send_message(
            check.chat_id, f'Бот перезапускался, проверка на {day_title(check.day)} не завершилась, а дата уже прошла.'
        )
        self.storage.remove_pending(check)

    async def _check_day(self, bot: Bot, check: PendingCheck, intro: str) -> None:
        """Проверяет день и отвечает в чат. Запись о проверке удаляется, когда пользователь получил хоть какой-то ответ
        или ответ ему больше не нужен: доступ закрыли или он заблокировал бота.

        Не в finally: при остановке бота (CancelledError) и если не ушло даже FAILED, запись остаётся и проверка
        повторится после старта. FAILED шлём здесь, а не в on_error: у повтора после старта нет update. Сбой отправки
        FAILED не пробрасываем: on_error отправил бы FAILED ещё раз, и ответ пришёл бы при оставшейся записи.
        """
        try:
            await self._answer_day(bot, check, intro)
        except Forbidden:  # пользователь заблокировал бота: ответ ему не нужен, повтор после старта — тоже
            log.info('/courts %s: пользователь заблокировал бота', check.day)
            self.storage.mark_left(check.chat_id)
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
        venues = [check.venue] if check.venue else list(self.sources)
        results = await asyncio.gather(*(self._venue_day(venue, check.day) for venue in venues))
        passed = next((result for result in results if isinstance(result, DayPassed)), None)
        if passed is not None:
            log.info('/courts %s: %s', check.day, passed)
            texts = [str(passed)]
        else:
            texts = split_message(format_day(check.day, results))
        if not self.access.allowed(check.chat_id):  # владелец заблокировал, пока шла проверка
            log.info('/courts %s: у пользователя больше нет доступа, ответ не отправляю', check.day)
            return
        for text in texts:
            await bot.send_message(check.chat_id, text)

    async def _venue_day(self, venue: Venue, day: date) -> VenueDay | DayPassed:
        """Слоты площадки; любой её сбой — в её разделе, чтобы остальные площадки всё равно ответили.

        DayPassed — день прошёл, пока проверка ждала очереди: это ответ на весь день, а не раздел площадки. Он
        возвращается, а не бросается: иначе gather бросил бы его сразу, а остальные площадки остались бы в очереди.
        """
        source, api = self.sources[venue]
        log.info('/courts %s %s: проверяю', venue, day)
        started = time.monotonic()
        try:
            slots = await api.call(source.slots_on, day)
        except (ApiError, OSError) as error:
            log.warning('/courts %s %s: ошибка за %.0f с: %s', venue, day, time.monotonic() - started, error)
            return VenueDay(venue, [], error=str(error) or type(error).__name__)
        except NotOpenYet as closed:
            log.info('/courts %s %s: %s', venue, day, closed)
            return VenueDay(venue, [], closed_after=closed.last_day)
        except DayPassed as passed:
            return passed
        except Exception:  # детали — в логе, пользователю они ничего не скажут
            log.error('/courts %s %s: необработанная ошибка', venue, day, exc_info=True)
            return VenueDay(venue, [], error=INTERNAL_ERROR)
        log.info('/courts %s %s: %d слотов за %.0f с', venue, day, len(slots), time.monotonic() - started)
        return VenueDay(venue, slots)
