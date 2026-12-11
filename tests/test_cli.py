import argparse

import pytest

from tennis_booking.cli import iso_day, year_month


@pytest.mark.parametrize(
    ('parse', 'value', 'message'),
    [(iso_day, '2026-13-01', 'нужна дата YYYY-MM-DD'), (year_month, '2026-13', 'нужен месяц YYYY-MM')],
)
def test_bad_argument_error_names_the_format(parse, value, message):  # иначе argparse пишет имя функции
    with pytest.raises(argparse.ArgumentTypeError, match=message):
        parse(value)
