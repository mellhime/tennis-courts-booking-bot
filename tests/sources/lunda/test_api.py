import hashlib
import json
import socket
import threading
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda import api as api_client
from tennis_booking.sources.lunda.api import CONNECT_RETRIES, LundaApi, signed_headers
from tennis_booking.sources.lunda.responses import parse_offers, parse_slot_times
from tests.sources.lunda.samples import CLUB, SETTINGS, load_fixture


@pytest.fixture
def lunda() -> SimpleNamespace:
    """`api` без сети: `respond(*ответы)` ставит ответы в очередь и возвращает список отправленных запросов."""
    queue: list[dict[str, Any] | httpx.Response | Exception] = []
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

    def respond(*responses: dict[str, Any] | httpx.Response | Exception) -> list[httpx.Request]:
        queue.extend(responses)
        return sent

    return SimpleNamespace(
        api=LundaApi(SETTINGS, request_delay=0, transport=httpx.MockTransport(handle)), respond=respond
    )


def test_signature_matches_the_widget():
    # sha256('Tue, 15 Dec 2026 18:35:58 GMT' + 'test-salt') в hex
    assert signed_headers(datetime(2026, 12, 15, 18, 35, 58, tzinfo=UTC), 'test-salt') == {
        'X-Date': 'Tue, 15 Dec 2026 18:35:58 GMT',
        'X-Api-Token': '93c93cc64ffc5860151278d78ce77e93f2d084adc609521e77e47c074e000122',
    }


def test_slot_times_sends_signed_widget_request(lunda):
    sent = lunda.respond(load_fixture('available-slots-2026-12-18.json'))

    times = lunda.api.slot_times(date(2026, 12, 18))

    assert times == parse_slot_times(load_fixture('available-slots-2026-12-18.json'), CLUB, date(2026, 12, 18))
    [request] = sent
    assert request.url == 'https://app.lundapadel.ru/api/booking2/available-slots'
    assert request.method == 'POST'
    assert request.headers['Content-Type'] == 'application/json'
    assert request.headers['Accept-Language'] == 'ru-RU'
    stamp = request.headers['X-Date']
    assert request.headers['X-Api-Token'] == hashlib.sha256((stamp + SETTINGS.salt).encode()).hexdigest()
    assert json.loads(request.content) == {
        'parameters': {
            'system': 'WIDGET',
            'sportType': 'TENNIS',
            'courtsCount': 1,
            'duration': 60,
            'clubUids': [CLUB.id],
            'date': '2026-12-18',
        }
    }


def test_max_date_asks_available_dates_of_the_club(lunda):
    sent = lunda.respond(load_fixture('available-dates.json'))

    assert lunda.api.max_date() == date(2026, 12, 31)
    [request] = sent
    assert request.url == 'https://app.lundapadel.ru/api/booking2/available-dates'
    assert json.loads(request.content)['parameters']['preferredClubs'] == [CLUB.id]


def test_offers_requests_one_start_time(lunda):
    sent = lunda.respond(load_fixture('offers-2026-12-18T08-00.json'))
    starts_at = datetime(2026, 12, 18, 8)

    slots = lunda.api.offers(starts_at)

    assert slots == parse_offers(load_fixture('offers-2026-12-18T08-00.json'), CLUB, starts_at, 60)
    [request] = sent
    assert request.url == 'https://app.lundapadel.ru/api/booking2/offers'
    assert json.loads(request.content)['parameters'] == {
        'system': 'WIDGET',
        'sportType': 'TENNIS',
        'courtsCount': 1,
        'duration': 60,
        'clubUid': CLUB.id,
        'slot': '2026-12-18T08:00:00',
    }


def test_http_error_is_api_error_and_logged(lunda, caplog):
    lunda.respond(httpx.Response(400, json={'developerErrorMessage': 'no mandatory result found'}))

    with pytest.raises(ApiError, match='HTTP 400'):
        lunda.api.slot_times(date(2026, 12, 18))
    assert 'no mandatory result found' in caplog.text


def test_not_json_is_api_error(lunda):
    lunda.respond(httpx.Response(200, content=b'<html>502 Bad Gateway</html>'))

    with pytest.raises(ApiError, match='не JSON'):
        lunda.api.slot_times(date(2026, 12, 18))


def test_no_connection_is_api_error(lunda):
    lunda.respond(httpx.ConnectTimeout('_ssl.c:1018: The handshake operation timed out'))

    with pytest.raises(ApiError, match='«Связист» не ответил: _ssl.c:1018: The handshake operation timed out'):
        lunda.api.slot_times(date(2026, 12, 18))


def test_corrupted_gzip_is_api_error(lunda):
    # stream, а не content: content httpx распаковывает уже в конструкторе Response, а не в запросе клиента
    lunda.respond(httpx.Response(200, headers={'Content-Encoding': 'gzip'}, stream=httpx.ByteStream(b'not gzip')))

    with pytest.raises(ApiError, match='«Связист» не ответил'):
        lunda.api.max_date()


@pytest.mark.parametrize(
    ('call', 'response', 'text'),
    [
        (LundaApi.max_date, httpx.ConnectTimeout('timed out'), '«Связист» не ответил: timed out'),
        (LundaApi.max_date, httpx.Response(400), '«Связист» ответил HTTP 400'),
        (LundaApi.max_date, httpx.Response(200, content=b'<html>'), 'ответ «Связиста» — не JSON'),
        (LundaApi.max_date, {}, 'неожиданный ответ «Связиста» available-dates'),
        (lambda api: api.slot_times(date(2026, 12, 18)), {}, 'неожиданный ответ «Связиста» available-slots'),
        (
            lambda api: api.slot_times(date(2026, 12, 18)),
            {'result': {'clubSlots': [{'club': {'uid': 'other'}}]}},
            '«Связист» вернул слоты клуба other',
        ),
        (
            lambda api: api.slot_times(date(2026, 12, 19)),
            load_fixture('available-slots-2026-12-18.json'),
            '«Связист» вернул слот 18.12 08:00 на запрос 19.12',
        ),
        (lambda api: api.offers(datetime(2026, 12, 18, 8)), {}, 'неожиданный ответ «Связиста» offers'),
    ],
)
def test_error_text_names_the_club_not_the_widget(lunda, call, response, text):
    """Текст ApiError видит пользователь: в /courts, /status и вместо календаря."""
    lunda.respond(response)

    with pytest.raises(ApiError) as error:
        call(lunda.api)

    assert str(error.value).startswith(text)
    assert 'Lunda' not in str(error.value)


def test_broken_tls_handshake_is_retried(monkeypatch):
    # TCP-соединение есть, а TLS-рукопожатие не проходит
    monkeypatch.setattr('httpcore._sync.connection.RETRIES_BACKOFF_FACTOR', 0)  # без паузы 0,5 с между попытками
    server = socket.create_server(('127.0.0.1', 0))
    monkeypatch.setattr(api_client, 'BASE_URL', f'https://127.0.0.1:{server.getsockname()[1]}/')
    connections = 0

    def drop() -> None:
        nonlocal connections
        while True:
            try:
                connection, _ = server.accept()
            except OSError:  # сервер закрыт
                return
            connections += 1
            connection.close()

    threading.Thread(target=drop, daemon=True).start()
    try:
        with pytest.raises(ApiError, match='«Связист» не ответил'):
            LundaApi(SETTINGS, request_delay=0).max_date()
    finally:
        server.close()
    assert connections == 1 + CONNECT_RETRIES
