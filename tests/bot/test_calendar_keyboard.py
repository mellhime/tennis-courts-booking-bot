import re
from datetime import date

from tennis_booking.bot.calendar_keyboard import (
    DAY_BUTTON,
    MONTH_BUTTON,
    NOOP,
    PICK_BUTTON,
    calendar_keyboard,
    parse_day_button,
    parse_month_button,
    parse_pick_button,
    pick_date_keyboard,
)
from tennis_booking.models import Venue

TODAY = date(2026, 12, 22)
LAST = date(2027, 1, 31)


def grid(keyboard) -> list[list[tuple[str, str]]]:
    return [[(button.text, button.callback_data) for button in row] for row in keyboard.inline_keyboard]


def test_month_grid_lets_pick_only_days_from_today_to_the_last_day():
    rows = grid(calendar_keyboard(None, TODAY, TODAY, LAST))

    assert rows[0] == [('Декабрь 2026', NOOP)]
    assert [text for text, _ in rows[1]] == ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    assert rows[2][:2] == [(' ', NOOP), ('1', NOOP)]  # 01.12 — вторник
    week = rows[5]  # 21–27.12
    assert week[0] == ('21', NOOP)
    assert week[1] == ('22', 'day:any:2026-12-22')
    assert rows[-2][-1] == (' ', NOOP)  # после 31.12 (чт): пустые клетки до воскресенья
    assert all(len(row) == 7 for row in rows[1:-1])
    assert rows[-1] == [(' ', NOOP), ('▶', 'cal:any:2027-01:2027-01-31')]  # раньше текущего месяца не листается


def test_last_month_of_booking_leads_back_only():
    rows = grid(calendar_keyboard(Venue.LUNDA, date(2027, 1, 1), TODAY, LAST))

    assert rows[0] == [('Январь 2027', NOOP)]
    assert ('31', 'day:lunda:2027-01-31') in rows[-2]
    assert rows[-1] == [('◀', 'cal:lunda:2026-12:2027-01-31'), (' ', NOOP)]


def test_days_after_the_last_day_are_not_pressable():
    rows = grid(calendar_keyboard(Venue.LUNDA, TODAY, TODAY, date(2026, 12, 25)))

    pressable = [text for row in rows for text, data in row if data.startswith('day:')]
    assert pressable == ['22', '23', '24', '25']
    assert rows[-1] == [(' ', NOOP), (' ', NOOP)]


def test_buttons_are_parsed_back_and_fit_telegram():
    rows = grid(calendar_keyboard(Venue.SPARTAK, date(2027, 1, 1), TODAY, LAST))
    datas = [data for row in rows for _, data in row if data != NOOP]

    assert all(len(data.encode()) <= 64 for data in datas)  # лимит callback_data
    assert parse_day_button('day:spartak:2027-01-05') == (Venue.SPARTAK, date(2027, 1, 5))
    assert parse_day_button('day:any:2027-01-05') == (None, date(2027, 1, 5))
    assert parse_month_button('cal:lunda:2026-12:2027-01-31') == (Venue.LUNDA, date(2026, 12, 1), LAST)
    assert all(re.match(DAY_BUTTON, data) or re.match(MONTH_BUTTON, data) for data in datas)


def test_pick_date_button_carries_the_club_and_the_month():
    [[(text, data)]] = grid(pick_date_keyboard(Venue.SPARTAK, date(2027, 1, 1)))

    assert (text, data) == ('Выбрать дату', 'pick:spartak:2027-01')
    assert len(data.encode()) <= 64  # лимит callback_data
    assert re.match(PICK_BUTTON, data)
    assert parse_pick_button(data) == (Venue.SPARTAK, date(2027, 1, 1))
