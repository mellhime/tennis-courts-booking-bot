import copy
import io
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest

from tennis_booking import api_client
from tennis_booking.api_client import ApiError, CalendarApi, debug_data
from tennis_booking.config import ApiSettings
from tennis_booking.models import Club, Court, Service

FIXTURES = Path(__file__).parent / 'fixtures'

HARD = Club(id='53f148cf-9f36-11ea-bbca-0050568bac88', title='КРЫТЫЕ КОРТЫ ХАРД')
HARD_FROM_4 = Service(id='fab7c4cc-c223-11eb-bbe3-005056830fce', title='Крытый корт Хард  от 4 человек', price=3100)
HARD_UP_TO_4 = Service(id='6b9ec62e-c223-11eb-bbe3-005056830fce', title='Крытый корт Хард до 4 человек', price=2600)
HARD_COURT_1 = Court(club=HARD, id='54c38bd0-9f55-11ea-bbca-0050568bac88', title='Корт №1', service=HARD_FROM_4)
UNKNOWN_ID = '00000000-0000-0000-0000-000000000000'


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


@pytest.fixture
def api_responses(monkeypatch: pytest.MonkeyPatch):
    """Заменяет HTTP-вызов: отдаёт заданные ответы по очереди и записывает отправленные запросы."""
    queue: list[dict[str, Any]] = []
    sent: list = []

    def urlopen(request, timeout):
        sent.append(request)
        return io.BytesIO(json.dumps(queue.pop(0)).encode())

    monkeypatch.setattr(api_client.urllib.request, 'urlopen', urlopen)

    def respond_with(*responses: dict[str, Any]) -> list:
        queue.extend(responses)
        return sent

    return respond_with


@pytest.fixture
def api() -> CalendarApi:
    return CalendarApi(ApiSettings(url='https://api.example.test/json/v2/', key='test-key'), request_delay=0)


def test_free_slots_sends_widget_request(api, api_responses):
    sent = api_responses(load_fixture('hard_week1_free_slots.json'))

    api.free_slots(HARD_COURT_1, week=1)

    [request] = sent
    assert request.full_url == 'https://api.example.test/json/v2/'
    assert request.get_method() == 'POST'
    assert request.get_header('Content-type') == 'text/plain;charset=UTF-8'
    assert json.loads(request.data) == {
        'method': 'getFitCalendar',
        'params': {
            'salonId': HARD.id,
            'calendarType': 'rent',
            'getAll': 'N',
            'one_list': True,
            'week_current': 1,
            'service_id': HARD_FROM_4.id,
            'room_id': HARD_COURT_1.id,
        },
        'lang': 'ru',
        'host_type': '',
        'api_key': 'test-key',
    }


def test_free_slots_returns_slots_of_the_week(api, api_responses):
    api_responses(load_fixture('hard_week1_free_slots.json'))

    week = api.free_slots(HARD_COURT_1, week=1)

    assert (week.first_day, week.last_day) == (date(2026, 12, 13), date(2026, 12, 20))
    assert len(week.slots) == 5
    assert all(slot.court == HARD_COURT_1 for slot in week.slots)
    assert all(datetime(2026, 12, 13) <= slot.starts_at < datetime(2026, 12, 21) for slot in week.slots)


def test_free_slots_returns_empty_list_for_week_without_slots(api, api_responses):
    api_responses(load_fixture('hard_week5_january_empty.json'))

    week = api.free_slots(HARD_COURT_1, week=5)

    assert (week.first_day, week.last_day) == (date(2027, 1, 10), date(2027, 1, 17))
    assert week.slots == ()


def test_free_slots_raises_when_api_substitutes_court(api, api_responses):
    # Реальный ответ на запрос с неизвестным room_id совпадает с hard_week0.json: API подставил корт №1.
    api_responses(load_fixture('hard_week0.json'))
    unknown_court = copy.replace(HARD_COURT_1, id=UNKNOWN_ID)

    with pytest.raises(ApiError, match='room_id'):
        api.free_slots(unknown_court, week=0)


def test_free_slots_raises_on_unexpected_slot_structure(api, api_responses):
    response = load_fixture('hard_week1_free_slots.json')
    del response['_debug']['rental_times'][0]['data_resp']['data'][0]['date_time']
    api_responses(response)

    with pytest.raises(ApiError, match='неожиданная структура'):
        api.free_slots(HARD_COURT_1, week=1)


def test_clubs_requests_without_club_service_and_room(api, api_responses):
    sent = api_responses(load_fixture('default_response.json'))

    clubs = api.clubs()

    params = json.loads(sent[0].data)['params']
    assert params['salonId'] == ''
    assert 'service_id' not in params
    assert 'room_id' not in params
    assert sorted(club.title for club in clubs) == ['КРЫТЫЕ КОРТЫ ГРУНТ', 'КРЫТЫЕ КОРТЫ ХАРД']


def test_clubs_raises_on_is_error(api, api_responses):
    api_responses({'isError': True, 'Message': 'Неверный ключ'})

    with pytest.raises(ApiError, match='Неверный ключ'):
        api.clubs()


def test_clubs_raises_when_1c_is_unavailable(api, api_responses):
    api_responses(load_fixture('error_1c_unavailable.json'))

    with pytest.raises(ApiError, match='Сервер временно не доступен'):
        api.clubs()


def test_services_returns_club_services(api, api_responses):
    api_responses(load_fixture('hard_week0.json'))

    assert api.services(HARD) == [HARD_FROM_4, HARD_UP_TO_4]


def test_courts_lists_club_courts_for_the_tariff(api, api_responses):
    api_responses(load_fixture('hard_week0.json'))

    courts = api.courts(HARD, HARD_FROM_4)

    assert [court.title for court in courts] == [f'Корт №{n}' for n in range(1, 11)]
    assert all(court.club == HARD and court.service == HARD_FROM_4 for court in courts)


def test_courts_raises_when_api_substitutes_tariff(api, api_responses):
    # В hard_week0.json корты запрошены по первому тарифу («от 4 человек»), а мы просим «до 4 человек».
    api_responses(load_fixture('hard_week0.json'))

    with pytest.raises(ApiError, match='service_id'):
        api.courts(HARD, HARD_UP_TO_4)


def test_debug_data_raises_when_1c_call_failed():
    response = load_fixture('hard_week1_free_slots.json')
    response['_debug']['rental_times'][0]['data_resp'] = {'result': False}

    with pytest.raises(ApiError, match='result=False'):
        debug_data(response, 'rental_times')


def test_debug_data_raises_when_call_is_missing():
    response = load_fixture('hard_week1_free_slots.json')
    del response['_debug']['rental_times']

    with pytest.raises(ApiError, match='rental_times'):
        debug_data(response, 'rental_times')
