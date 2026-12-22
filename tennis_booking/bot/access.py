"""Доступ к боту: `/start`, справка, проверка перед командой и `/users` для владельца."""

import logging
from collections.abc import Callable
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from tennis_booking.bot.menu import MENU
from tennis_booking.bot_messages import DENIED, HELP, OWNER_HELP, START_FIRST, format_users
from tennis_booking.storage import Storage, User, UserStatus

USER_BUTTON = r'^(block|unblock):-?\d+$'  # callback_data кнопок /users: действие и chat_id
USER_ACTIONS = {'block': (UserStatus.BLOCKED, 'Заблокирован'), 'unblock': (UserStatus.ACTIVE, 'Разблокирован')}

log = logging.getLogger(__name__)


class Access:
    def __init__(self, now: Callable[[], datetime], storage: Storage, owner_chat_id: int) -> None:
        self.now = now  # когда пользователь пришёл
        self.storage = storage
        self.owner_chat_id = owner_chat_id

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/start делает человека пользователем: с этого момента он получает ответы и уведомления."""
        chat_id = update.effective_chat.id
        if chat_id != self.owner_chat_id:
            status = self.storage.user_status(chat_id)
            if status is UserStatus.BLOCKED:
                log.info('/start: отказ заблокированному пользователю')
                await update.effective_message.reply_text(DENIED)
                return
            if status is None:
                user = update.effective_user
                name = f'{user.full_name} (@{user.username})' if user.username else user.full_name
                self.storage.add_user(chat_id, name, self.now())
                log.info('/start: новый пользователь')
            elif status is UserStatus.LEFT:
                self.storage.set_user_status(chat_id, UserStatus.ACTIVE)
                log.info('/start: пользователь вернулся')
        await update.effective_message.reply_text(self._help(chat_id), reply_markup=MENU)

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.can_use_bot(update):
            return
        log.info('/help')
        await update.effective_message.reply_text(self._help(update.effective_chat.id), reply_markup=MENU)

    async def users(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Только владельцу: список пользователей с кнопками блокировки."""
        log.info('/users')
        users = self.storage.users()
        await update.effective_message.reply_text(format_users(users), reply_markup=users_keyboard(users))

    async def user_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Кнопка из /users. Ставит нужный статус, а не переключает: повторное и устаревшее нажатие ничего не ломают."""
        query = update.callback_query
        if query.from_user.id != self.owner_chat_id:
            await query.answer()
            return
        action, chat_id = query.data.split(':')
        status, done = USER_ACTIONS[action]
        self.storage.set_user_status(int(chat_id), status)
        log.info('/users: пользователь %s', done.lower())
        await query.answer(done)
        users = self.storage.users()
        text, keyboard = format_users(users), users_keyboard(users)
        # Без изменений не правим: Telegram ответил бы ошибкой «message is not modified»
        if (text, keyboard) != (query.message.text, query.message.reply_markup):
            await query.edit_message_text(text, reply_markup=keyboard)

    def recipients(self) -> list[int]:
        """Кому сейчас идут уведомления: владелец и активные пользователи — те же, кого пускает allowed."""
        return [self.owner_chat_id, *self.storage.active_users()]

    def allowed(self, chat_id: int) -> bool:
        """Владелец и активные пользователи. Проверка и перед командой, и перед ответом: доступ могли закрыть, пока
        шла проверка."""
        return chat_id == self.owner_chat_id or self.storage.user_status(chat_id) is UserStatus.ACTIVE

    async def can_use_bot(self, update: Update) -> bool:
        """Пускает тех, кого пускает allowed; остальным отвечает, почему нет. В журнал — без ID и имён.

        Отвечает в чат, а не на сообщение: у кнопки в старом сообщении Telegram может не прислать само сообщение.
        """
        chat_id = update.effective_chat.id
        if self.allowed(chat_id):
            return True
        status = self.storage.user_status(chat_id)
        if status is UserStatus.BLOCKED:
            log.info('Отказ заблокированному пользователю')
            await update.effective_chat.send_message(DENIED)
        else:  # ещё не нажимал Start или заблокировал бота и вернулся
            log.info('Сообщение до /start')
            await update.effective_chat.send_message(START_FIRST)
        return False

    def _help(self, chat_id: int) -> str:
        return OWNER_HELP if chat_id == self.owner_chat_id else HELP


def users_keyboard(users: list[User]) -> InlineKeyboardMarkup | None:
    """Кнопки под /users: заблокированного — разблокировать, остальных (и выбывших, если вернутся) — заблокировать."""
    rows = [
        [
            InlineKeyboardButton(f'Разблокировать: {user.name}', callback_data=f'unblock:{user.chat_id}')
            if user.status is UserStatus.BLOCKED
            else InlineKeyboardButton(f'Заблокировать: {user.name}', callback_data=f'block:{user.chat_id}')
        ]
        for user in users
    ]
    return InlineKeyboardMarkup(rows) if rows else None
