from urllib.parse import parse_qsl, urlsplit

from tennis_booking.models import Club
from tennis_booking.sources.lunda.booking import booking_url
from tests.sources.lunda.samples import CLUB


def test_booking_url_opens_tennis_courts_of_the_club():
    assert booking_url(CLUB) == (
        'https://app.lundapadel.ru/create-booking-web?preferredClubs=00000000-0000-4000-8000-000000000001'
        '&sportType=TENNIS'
    )


def test_booking_url_quotes_the_club_id():
    url = urlsplit(booking_url(Club(id='a&sportType=X#/ ?"><b>', title='Стадион')))

    assert (url.netloc, url.path, url.fragment) == ('app.lundapadel.ru', '/create-booking-web', '')
    assert parse_qsl(url.query) == [('preferredClubs', 'a&sportType=X#/ ?"><b>'), ('sportType', 'TENNIS')]
