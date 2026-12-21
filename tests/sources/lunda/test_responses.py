import copy
from datetime import date, datetime

import pytest

from tennis_booking.models import Club
from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda.api import CLUB
from tennis_booking.sources.lunda.responses import parse_max_date, parse_offers, parse_slot_times
from tests.sources.lunda.samples import load_fixture

DEC_18 = date(2026, 12, 18)
DEC_19 = date(2026, 12, 19)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute)


def test_max_date():
    assert parse_max_date(load_fixture('available-dates.json')) == date(2026, 12, 31)


@pytest.mark.parametrize('response', [{}, {'result': {'maxDate': None}}, {'result': {'maxDate': '31.12.2026'}}])
def test_unexpected_dates_response_is_api_error(response):
    with pytest.raises(ApiError, match='available-dates'):
        parse_max_date(response)


def test_slot_times_of_the_day():
    times = parse_slot_times(load_fixture('available-slots-2026-12-18.json'), CLUB, DEC_18)

    assert times == [at(DEC_18, 8), at(DEC_18, 10), at(DEC_18, 10, 30), at(DEC_18, 23)]


def test_slot_times_skip_other_durations():
    times = parse_slot_times(load_fixture('available-slots-2026-12-19.json'), CLUB, DEC_19)

    assert times == [at(DEC_19, 7), at(DEC_19, 21, 30), at(DEC_19, 22), at(DEC_19, 23)]  # без 22:30 на 90 минут


def test_slot_times_of_another_day_are_api_error():
    with pytest.raises(ApiError, match='18.12 08:00 на запрос 19.12'):
        parse_slot_times(load_fixture('available-slots-2026-12-18.json'), CLUB, DEC_19)


def test_slot_times_of_another_club_are_api_error():
    with pytest.raises(ApiError, match='вместо other'):
        parse_slot_times(load_fixture('available-slots-2026-12-18.json'), Club(id='other', title='Другой'), DEC_18)


@pytest.mark.parametrize('response', [{}, {'result': None}, {'result': {'clubSlots': [{'club': {}}]}}])
def test_unexpected_slots_response_is_api_error(response):
    with pytest.raises(ApiError, match='available-slots'):
        parse_slot_times(response, CLUB, DEC_18)


def test_offer_is_a_slot_of_a_court_category_at_base_price():
    [slot] = parse_offers(load_fixture('offers-2026-12-18T08-00.json'), CLUB, at(DEC_18, 8), 60)

    assert slot.court.club == CLUB
    assert (slot.court.id, slot.court.title) == ('auto-0000002', 'Крытые одиночные корты')
    assert slot.court.service.title == 'Менее 4 человек'  # надбавка «4 и более человека» в цену не входит
    assert (slot.starts_at, slot.length_min, slot.price) == (at(DEC_18, 8), 60, 2900)


def test_each_free_category_is_a_slot():
    slots = parse_offers(load_fixture('offers-2026-12-19T07-00.json'), CLUB, at(DEC_19, 7), 60)

    assert [(slot.court.title, slot.price) for slot in slots] == [
        ('Крытые одиночные корты', 2500),
        ('Крытые парные корты', 2500),
    ]


def test_offer_with_two_categories_is_api_error():
    response = load_fixture('offers-2026-12-19T07-00.json')
    offer = response['result']['oneCourtOffers'][0]
    offer['categories'].append(copy.deepcopy(offer['categories'][0]))

    with pytest.raises(ApiError, match='offers'):
        parse_offers(response, CLUB, at(DEC_19, 7), 60)


def test_offer_without_base_tariff_is_api_error():
    response = load_fixture('offers-2026-12-18T08-00.json')
    for item in response['result']['oneCourtOffers'][0]['categories'][0]['tariffModifier']['items']:
        item['price'] = 500

    with pytest.raises(ApiError, match='offers'):
        parse_offers(response, CLUB, at(DEC_18, 8), 60)
