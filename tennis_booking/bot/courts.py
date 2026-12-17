"""`/courts`: свободные корты на дату и повтор проверок, прерванных остановкой бота."""

import asyncio
import logging
import time
from datetime import date

from telegram import Bot, Update
from telegram.error import Forbidden
from telegram.ext import ContextTypes

from tennis_booking.bot.access import Access
from tennis_booking.bot.api_queue import ApiQueue
from tennis_booking.bot_messages import FAILED, day_title, format_day, parse_day, split_message
from tennis_booking.court_service import CourtService
from tennis_booking.responses import ApiError
from tennis_booking.storage import PendingCheck, Storage

log = logging.getLogger(__name__)


class DayChecks:
    def __init__(self, service: CourtService, storage: Storage, access: Access, api: ApiQueue) -> None:
        self.service = service
        self.storage = storage
        self.access = access
        self.api = api
        # Чат → дата его идущей /courts: одна проверка на пользователя, чтобы один человек не занял очередь к API.
        # В памяти, а не pending_checks: запись там переживает сбой отправки и заперла бы /courts до рестарта
        self.running: dict[int, date] = {}

    async def courts(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.access.can_use_bot(update):
            return
        message = update.effective_message
        try:
            day = parse_day(context.args, today=self.service.now().date())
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
            check = self.storage.add_pending(chat_id, day)
            await self._check_day(context.bot, check, f'Проверяю {day_title(day)}, это до полуминуты…')
        finally:
            del self.running[chat_id]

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
        log.info('/courts %s: проверяю', check.day)
        started = time.monotonic()
        try:
            slots = await self.api.call(self.service.slots_on, check.day)
        except (ApiError, OSError) as error:
            log.warning('/courts %s: ошибка за %.0f с: %s', check.day, time.monotonic() - started, error)
            texts = [f'Не удалось получить расписание: {error}\nПопробуй позже.']
        except ValueError as error:  # дата прошла, пока проверка ждала очереди к API
            log.info('/courts %s: %s', check.day, error)
            texts = [str(error)]
        else:
            log.info('/courts %s: %d слотов за %.0f с', check.day, len(slots), time.monotonic() - started)
            texts = split_message(format_day(check.day, slots))
        if not self.access.allowed(check.chat_id):  # владелец заблокировал, пока шла проверка
            log.info('/courts %s: у пользователя больше нет доступа, ответ не отправляю', check.day)
            return
        for text in texts:
            await bot.send_message(check.chat_id, text)
