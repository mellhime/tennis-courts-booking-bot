"""Календарь для выбора даты /courts: inline-сетка месяца и разбор её кнопок. Без Telegram-вызовов и без состояния.

Кнопки несут всё, что нужно для ответа: клуб, месяц или день и последний день записи. Листание месяцев поэтому не
спрашивает API, а устаревший календарь всё равно проверяется заново, когда по нему выбирают день.

Здесь же кнопка «Выбрать дату» под уведомлением об открытии записи. В ней последнего дня нет: уведомление могут открыть
через недели, поэтому календарь по ней спрашивает его заново.
"""

import calendar
from datetime import date, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from tennis_booking.dates import next_month
from tennis_booking.models import Venue

ANY = 'any'  # клуб в кнопке, когда выбран любой
VENUES = '|'.join([ANY, *Venue])
MONTH_BUTTON = rf'^cal:({VENUES}):\d{{4}}-\d{{2}}:\d{{4}}-\d{{2}}-\d{{2}}$'  # клуб, месяц, последний день записи
DAY_BUTTON = rf'^day:({VENUES}):\d{{4}}-\d{{2}}-\d{{2}}$'  # клуб и день
PICK_BUTTON = rf'^pick:({"|".join(Venue)}):\d{{4}}-\d{{2}}$'  # клуб и месяц уведомления
NOOP = 'noop'  # заголовок, дни недели, пустые клетки и недоступные дни
MONTHS = [
    'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
    'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь',
]  # fmt: skip
WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
BLANK = ' '  # пустой текст кнопки Telegram не принимает


def calendar_keyboard(venue: Venue | None, month: date, today: date, last_day: date) -> InlineKeyboardMarkup:
    """Месяц `month` (любое число): нажимаются дни из [today, last_day]; ◀ ▶ — к соседним месяцам этого отрезка."""
    first = month.replace(day=1)
    club = venue or ANY
    rows = [
        [InlineKeyboardButton(f'{MONTHS[first.month - 1]} {first.year}', callback_data=NOOP)],
        [InlineKeyboardButton(weekday, callback_data=NOOP) for weekday in WEEKDAYS],
    ]
    for week in calendar.Calendar().monthdayscalendar(first.year, first.month):
        row = []
        for number in week:
            day = first.replace(day=number) if number else None
            if day and today <= day <= last_day:
                row.append(InlineKeyboardButton(str(number), callback_data=f'day:{club}:{day.isoformat()}'))
            else:
                row.append(InlineKeyboardButton(str(number) if number else BLANK, callback_data=NOOP))
        rows.append(row)
    previous = (first - timedelta(days=1)).replace(day=1)
    following = next_month(first)
    rows.append(
        [
            _month_button('◀', club, previous, last_day) if previous >= today.replace(day=1) else _blank(),
            _month_button('▶', club, following, last_day) if following <= last_day else _blank(),
        ]
    )
    return InlineKeyboardMarkup(rows)


def pick_date_keyboard(venue: Venue, month: date) -> InlineKeyboardMarkup:
    """Кнопка под уведомлением об открытии `month` в клубе: открывает его календарь."""
    return InlineKeyboardMarkup([[InlineKeyboardButton('Выбрать дату', callback_data=f'pick:{venue}:{month:%Y-%m}')]])


def parse_month_button(data: str) -> tuple[Venue | None, date, date]:
    """Клуб (None — любой), первое число месяца и последний день записи."""
    _, club, month, last_day = data.split(':')
    return _venue(club), date.fromisoformat(f'{month}-01'), date.fromisoformat(last_day)


def parse_day_button(data: str) -> tuple[Venue | None, date]:
    """Клуб (None — любой) и день — из кнопки дня или «Следить за кортами на эту дату»."""
    _, club, day = data.split(':')
    return _venue(club), date.fromisoformat(day)


def parse_pick_button(data: str) -> tuple[Venue, date]:
    """Клуб и первое число месяца из уведомления."""
    _, club, month = data.split(':')
    return Venue(club), date.fromisoformat(f'{month}-01')


def _month_button(text: str, club: str, month: date, last_day: date) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=f'cal:{club}:{month:%Y-%m}:{last_day.isoformat()}')


def _blank() -> InlineKeyboardButton:
    return InlineKeyboardButton(BLANK, callback_data=NOOP)


def _venue(club: str) -> Venue | None:
    return None if club == ANY else Venue(club)
