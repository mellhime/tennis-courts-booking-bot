"""Доступ к боту: `/start`, справка, проверка перед командой и `/users` для владельца."""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, MaybeInaccessibleMessage, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from tennis_booking.bot.menu import MENU
from tennis_booking.bot_messages import DENIED, HELP, OWNER_HELP, START_FIRST, format_users, users_page, users_pages
from tennis_booking.storage import Storage, User, UserStatus

# callback_data кнопок /users: действие, chat_id и страница списка, на которой кнопка; листание — страница
USER_BUTTON = r'^(block|unblock):-?\d+:\d+$'
USERS_PAGE_BUTTON = r'^users:\d+$'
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
        """Только владельцу: первая страница списка пользователей с кнопками блокировки."""
        log.info('/users')
        users = self.storage.users()
        await update.effective_message.reply_text(format_users(users, 0), reply_markup=users_keyboard(users, 0))

    async def user_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Кнопка из /users. Ставит нужный статус, а не переключает: повторное и устаревшее нажатие ничего не ломают."""
        query = update.callback_query
        if query.from_user.id != self.owner_chat_id:
            await query.answer()
            return
        action, chat_id, page = query.data.split(':')
        status, done = USER_ACTIONS[action]
        self.storage.set_user_status(int(chat_id), status)
        log.info('/users: пользователь %s', done.lower())
        await query.answer(done)
        await self._show_users(context.bot, query.message, int(page))

    async def users_page_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """◀ ▶ под /users: другая страница в том же сообщении."""
        query = update.callback_query
        await query.answer()
        if query.from_user.id == self.owner_chat_id:
            await self._show_users(context.bot, query.message, int(query.data.removeprefix('users:')))

    async def _show_users(self, bot: Bot, message: MaybeInaccessibleMessage, page: int) -> None:
        """Перерисовывает страницу. Пользователи не удаляются, так что страница из старой кнопки есть всегда.

        Правит по ID, а не через query: старое сообщение Telegram может прислать недоступным, и query его не правит.
        """
        users = self.storage.users()
        with ignore_unchanged():
            await bot.edit_message_text(
                format_users(users, page),
                chat_id=message.chat.id,
                message_id=message.message_id,
                reply_markup=users_keyboard(users, page),
            )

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


@contextmanager
def ignore_unchanged() -> Iterator[None]:
    """Правка сообщения, которое уже такое, — не ошибка: кнопку нажали повторно.

    Заранее со снимком сообщения в query не сверить: при двойном нажатии он устарел.
    """
    try:
        yield
    except BadRequest as error:
        if not error.message.startswith('Message is not modified'):
            raise


def users_keyboard(users: list[User], page: int) -> InlineKeyboardMarkup | None:
    """Кнопки под страницей /users: заблокированного — разблокировать, остальных (и выбывших, если вернутся) —
    заблокировать; ниже ◀ ▶, если страниц несколько."""
    rows = [
        [
            InlineKeyboardButton(f'Разблокировать: {user.name}', callback_data=f'unblock:{user.chat_id}:{page}')
            if user.status is UserStatus.BLOCKED
            else InlineKeyboardButton(f'Заблокировать: {user.name}', callback_data=f'block:{user.chat_id}:{page}')
        ]
        for user in users_page(users, page)
    ]
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton('◀', callback_data=f'users:{page - 1}'))
    if page < users_pages(users) - 1:
        nav.append(InlineKeyboardButton('▶', callback_data=f'users:{page + 1}'))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows) if rows else None
