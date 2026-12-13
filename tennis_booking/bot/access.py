"""Доступ к боту: `/start`, справка, проверка перед командой и `/users` для владельца."""

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from tennis_booking.bot_messages import DENIED, HELP, OWNER_HELP, START_FIRST, format_users
from tennis_booking.court_service import CourtService
from tennis_booking.storage import Storage, User, UserStatus

USER_BUTTON = r'^(block|unblock):-?\d+$'  # callback_data кнопок /users: действие и chat_id

log = logging.getLogger(__name__)


class Access:
    def __init__(self, service: CourtService, storage: Storage, owner_chat_id: int) -> None:
        self.service = service  # только часы: когда пользователь пришёл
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
                self.storage.add_user(chat_id, name, self.service.now())
                log.info('/start: новый пользователь')
            elif status is UserStatus.LEFT:
                self.storage.set_user_status(chat_id, UserStatus.ACTIVE)
                log.info('/start: пользователь вернулся')
        await update.effective_message.reply_text(OWNER_HELP if chat_id == self.owner_chat_id else HELP)

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self.can_use_bot(update):
            return
        log.info('/help')
        owner = update.effective_chat.id == self.owner_chat_id
        await update.effective_message.reply_text(OWNER_HELP if owner else HELP)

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
        status = UserStatus.BLOCKED if action == 'block' else UserStatus.ACTIVE
        self.storage.set_user_status(int(chat_id), status)
        log.info('/users: пользователь %s', 'заблокирован' if status is UserStatus.BLOCKED else 'разблокирован')
        await query.answer('Заблокирован' if status is UserStatus.BLOCKED else 'Разблокирован')
        users = self.storage.users()
        text, keyboard = format_users(users), users_keyboard(users)
        # Без изменений не правим: Telegram ответил бы ошибкой «message is not modified»
        if (text, keyboard) != (query.message.text, query.message.reply_markup):
            await query.edit_message_text(text, reply_markup=keyboard)

    async def can_use_bot(self, update: Update) -> bool:
        """Пускает владельца и активных пользователей; остальным отвечает, почему нет. В журнал — без ID и имён."""
        chat_id = update.effective_chat.id
        if chat_id == self.owner_chat_id:
            return True
        status = self.storage.user_status(chat_id)
        if status is UserStatus.ACTIVE:
            return True
        if status is UserStatus.BLOCKED:
            log.info('Отказ заблокированному пользователю')
            await update.effective_message.reply_text(DENIED)
        else:  # ещё не нажимал Start или заблокировал бота и вернулся
            log.info('Сообщение до /start')
            await update.effective_message.reply_text(START_FIRST)
        return False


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
