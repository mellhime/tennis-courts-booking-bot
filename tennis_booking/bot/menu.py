"""Кнопки под полем ввода: клуб → календарь его дат, «Статус», «Справка». Приходят с ответом на /start и /help."""

from telegram import ReplyKeyboardMarkup

from tennis_booking.bot_messages import VENUE_TITLES
from tennis_booking.models import Venue

STATUS = 'Статус'
HELP = 'Справка'  # отдельного обработчика нет: любой непонятный текст получает справку
MENU_CLUBS = {VENUE_TITLES[Venue.SPARTAK]: Venue.SPARTAK, VENUE_TITLES[Venue.LUNDA]: Venue.LUNDA, 'Любой клуб': None}
# Принимаемые тексты. Клавиатура остаётся у пользователя до следующего /start или /help, и в ней может быть «Lunda»
CLUB_BUTTONS = MENU_CLUBS | {'Lunda': Venue.LUNDA}
MENU = ReplyKeyboardMarkup([list(MENU_CLUBS), [STATUS, HELP]], resize_keyboard=True, is_persistent=True)
