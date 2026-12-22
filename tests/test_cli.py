import argparse

import pytest

from tennis_booking.cli import iso_day, slots_on, year_month
from tennis_booking.sources import ApiError
from tests.bot.helpers import DAY, HARD, FakeService, slot


@pytest.mark.parametrize(
    ('parse', 'value', 'message'),
    [(iso_day, '2026-13-01', 'нужна дата YYYY-MM-DD'), (year_month, '2026-13', 'нужен месяц YYYY-MM')],
)
def test_bad_argument_error_names_the_format(parse, value, message):  # иначе argparse пишет имя функции
    with pytest.raises(argparse.ArgumentTypeError, match=message):
        parse(value)


def test_day_shows_other_clubs_when_one_fails(capsys):
    spartak = FakeService(slots=[slot(HARD, 'Корт №1', 10)])
    lunda = FakeService(error=ApiError('Lunda ответила HTTP 400'))

    assert slots_on(DAY, {'Спартак': spartak, 'Lunda': lunda}) == (spartak.slots, False)
    assert capsys.readouterr().err == 'Lunda: ошибка: Lunda ответила HTTP 400\n'
