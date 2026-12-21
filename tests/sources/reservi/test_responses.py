import copy
from datetime import date, datetime

import pytest

from tennis_booking.sources import ApiError
from tennis_booking.sources.reservi.responses import (
    debug_data,
    parse_clubs,
    parse_courts,
    parse_services,
    parse_week,
)
from tests.sources.reservi.samples import HARD, HARD_COURT_1, HARD_FROM_4, HARD_UP_TO_4, load_fixture

UNKNOWN_ID = '00000000-0000-0000-0000-000000000000'


def test_parse_week_returns_slots_of_the_week():
    week = parse_week(load_fixture('hard_week1_free_slots.json'), HARD_COURT_1)

    assert (week.first_day, week.last_day) == (date(2026, 12, 13), date(2026, 12, 20))
    assert len(week.slots) == 5
    assert all(slot.court == HARD_COURT_1 for slot in week.slots)
    assert all(datetime(2026, 12, 13) <= slot.starts_at < datetime(2026, 12, 21) for slot in week.slots)


def test_parse_week_without_slots():
    week = parse_week(load_fixture('hard_week5_january_empty.json'), HARD_COURT_1)

    assert (week.first_day, week.last_day) == (date(2027, 1, 10), date(2027, 1, 17))
    assert week.slots == ()


def test_parse_week_raises_when_api_substitutes_court():
    # Реальный ответ на запрос с неизвестным room_id совпадает с hard_week0.json: API подставил корт №1.
    unknown_court = copy.replace(HARD_COURT_1, id=UNKNOWN_ID)

    with pytest.raises(ApiError, match='room_id'):
        parse_week(load_fixture('hard_week0.json'), unknown_court)


def test_parse_week_raises_on_unexpected_slot_structure():
    response = load_fixture('hard_week1_free_slots.json')
    del response['_debug']['rental_times'][0]['data_resp']['data'][0]['date_time']

    with pytest.raises(ApiError, match='неожиданная структура'):
        parse_week(response, HARD_COURT_1)


def test_parse_clubs():
    clubs = parse_clubs(load_fixture('default_response.json'))

    assert sorted(club.title for club in clubs) == ['КРЫТЫЕ КОРТЫ ГРУНТ', 'КРЫТЫЕ КОРТЫ ХАРД']


def test_parse_services():
    assert parse_services(load_fixture('hard_week0.json'), HARD) == [HARD_FROM_4, HARD_UP_TO_4]


def test_parse_courts_lists_club_courts_for_the_tariff():
    courts = parse_courts(load_fixture('hard_week0.json'), HARD, HARD_FROM_4)

    assert [court.title for court in courts] == [f'Корт №{n}' for n in range(1, 11)]
    assert all(court.club == HARD and court.service == HARD_FROM_4 for court in courts)


def test_parse_courts_raises_when_api_substitutes_tariff():
    # В hard_week0.json корты запрошены по первому тарифу («от 4 человек»), а мы ждём «до 4 человек».
    with pytest.raises(ApiError, match='service_id'):
        parse_courts(load_fixture('hard_week0.json'), HARD, HARD_UP_TO_4)


def test_parse_courts_raises_when_club_has_no_courts():
    response = load_fixture('hard_week0.json')
    response['_debug']['rental_rooms'][0]['data_resp'] = {'result': True, 'data': []}

    with pytest.raises(ApiError, match='нет кортов'):
        parse_courts(response, HARD, HARD_FROM_4)


def test_debug_data_raises_when_1c_call_failed():
    response = load_fixture('hard_week1_free_slots.json')
    response['_debug']['rental_times'][0]['data_resp'] = {'result': False}

    with pytest.raises(ApiError, match='result=False'):
        debug_data(response, 'rental_times')


@pytest.mark.parametrize(
    ('data_resp', 'kind'), [({'result': True}, 'NoneType'), ({'result': True, 'data': {}}, 'dict')]
)
def test_debug_data_raises_when_1c_returns_no_list(data_resp, kind):  # не «слотов нет»
    response = load_fixture('hard_week1_free_slots.json')
    response['_debug']['rental_times'][0]['data_resp'] = data_resp

    with pytest.raises(ApiError, match=f'data типа {kind} вместо списка'):
        debug_data(response, 'rental_times')


def test_debug_data_raises_when_call_is_missing():
    response = load_fixture('hard_week1_free_slots.json')
    del response['_debug']['rental_times']

    with pytest.raises(ApiError, match='rental_times'):
        debug_data(response, 'rental_times')


def test_debug_data_raises_when_debug_output_is_disabled():
    response = load_fixture('hard_week1_free_slots.json')
    del response['_debug']

    with pytest.raises(ApiError, match='SLIDER.LIST'):
        debug_data(response, 'rental_times')
