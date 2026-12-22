"""Кнопки под полем ввода: клуб → календарь его дат, «Статус», «Справка». Приходят с ответом на /start и /help."""

from telegram import ReplyKeyboardMarkup

from tennis_booking.bot_messages import VENUE_TITLES
from tennis_booking.models import Venue

STATUS = 'Статус'
HELP = 'Справка'  # отдельного обработчика нет: любой непонятный текст получает справку
CLUB_BUTTONS = {VENUE_TITLES[Venue.SPARTAK]: Venue.SPARTAK, VENUE_TITLES[Venue.LUNDA]: Venue.LUNDA, 'Любой клуб': None}
MENU = ReplyKeyboardMarkup([list(CLUB_BUTTONS), [STATUS, HELP]], resize_keyboard=True, is_persistent=True)
