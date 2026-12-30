from datetime import date
from urllib.parse import parse_qsl, urlsplit

from tennis_booking.models import Club, Court, Service
from tennis_booking.sources.reservi.booking import booking_url
from tests.sources.reservi.samples import HARD_COURT_1

DAY = date(2027, 1, 3)


def test_booking_url_opens_the_day_of_the_club_and_tariff():
    assert booking_url(HARD_COURT_1, DAY) == (
        'https://tenniscentre-spartak.ru/arenda/#club_id=53f148cf-9f36-11ea-bbca-0050568bac88&type=rent'
        '&service_id=fab7c4cc-c223-11eb-bbe3-005056830fce&show_type=day&day=2027-01-03'
    )


def test_booking_url_quotes_ids_from_the_api():
    club = Club(id='a&day=1#/ ?', title='Хард')
    court = Court(club=club, id='1', title='Корт №1', service=Service(id='"><b>&', title='до N человек', price=1))

    url = urlsplit(booking_url(court, DAY))

    assert (url.netloc, url.path, url.query) == ('tenniscentre-spartak.ru', '/arenda/', '')
    assert parse_qsl(url.fragment) == [
        ('club_id', 'a&day=1#/ ?'),
        ('type', 'rent'),
        ('service_id', '"><b>&'),
        ('show_type', 'day'),
        ('day', '2027-01-03'),
    ]
