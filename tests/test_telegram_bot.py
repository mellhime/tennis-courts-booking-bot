import asyncio
import logging
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tennis_booking.models import Club, Court, Service, Slot
from tennis_booking.responses import ApiError
from tennis_booking.telegram_bot import DENIED, FAILED, TELEGRAM_LIMIT, CourtsBot, format_day, parse_day, split_message

OWNER = 111
STRANGER = 222
NOW = datetime(2026, 12, 7, 13, 0)
DAY = date(2026, 12, 12)
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')
HARD = Club(id='hard', title='КРЫТЫЕ КОРТЫ ХАРД')


def slot(club: Club, court_title: str, hour: int, price: int = 3400) -> Slot:
    service = Service(id=f'{club.id}-small', title='до N человек', price=price)
    court = Court(club=club, id=court_title, title=court_title, service=service)
    return Slot(court=court, starts_at=datetime(2026, 12, 12, hour), length_min=60, price=price)


class FakeService:
    def __init__(self, slots: list[Slot] = (), error: Exception | None = None) -> None:
        self.slots = list(slots)
        self.error = error
        self.days: list[date] = []

    def now(self) -> datetime:
        return NOW

    def slots_on(self, day: date) -> list[Slot]:
        self.days.append(day)
        if self.error:
            raise self.error
        return self.slots


def send(handler, chat_id: int, args: list[str] = (), error: Exception | None = None) -> list[str]:
    """Вызывает обработчик бота как Telegram и возвращает тексты ответов."""
    message = SimpleNamespace(reply_text=AsyncMock())
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id), effective_message=message)
    asyncio.run(handler(update, SimpleNamespace(args=list(args), error=error)))
    return [call.args[0] for call in message.reply_text.await_args_list]


@pytest.mark.parametrize('arg', ['2026-12-12', '2026-12-12.', '«2026-12-12»', '"2026-12-12",'])
def test_parse_day(arg):
    assert parse_day([arg], today=NOW.date()) == DAY


@pytest.mark.parametrize(
    ('args', 'error'),
    [([], 'Укажи дату'), (['12.12'], 'Не понял дату «12.12»'), (['2026-12-06'], '06.12.2026 уже прошло')],
)
def test_parse_day_rejects_bad_input(args, error):
    with pytest.raises(ValueError, match=error):
        parse_day(args, today=NOW.date())


def test_format_day_groups_slots_by_club():
    slots = [slot(CLAY, 'Корт №2', 7, 3600), slot(HARD, 'Корт №1', 7), slot(CLAY, 'Корт №1', 22, 2900)]

    assert format_day(DAY, slots) == (
        '12.12 (сб), свободных слотов: 3\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ГРУНТ\n'
        '07:00  Корт №2 — 3600₽\n'
        '22:00  Корт №1 — 2900₽\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ХАРД\n'
        '07:00  Корт №1 — 3400₽'
    )


def test_format_day_without_slots_does_not_claim_the_reason():
    assert format_day(DAY, []) == '12.12 (сб): свободных кортов нет — всё занято или запись ещё не открыта.'


def test_split_message_keeps_lines_and_limit():
    text = '\n'.join(f'{n:03} — строка с кириллицей' for n in range(500))

    chunks = split_message(text)

    assert len(chunks) > 1
    assert all(len(chunk.encode('utf-16-le')) <= 2 * TELEGRAM_LIMIT for chunk in chunks)
    assert '\n'.join(chunks) == text


def test_courts_replies_with_free_slots():
    service = FakeService(slots=[slot(HARD, 'Корт №1', 7)])

    replies = send(CourtsBot(service, OWNER).courts, OWNER, ['2026-12-12'])

    assert service.days == [DAY]
    assert replies == [
        'Проверяю 12.12 (сб), это около минуты…',
        '12.12 (сб), свободных слотов: 1\n\nКРЫТЫЕ КОРТЫ ХАРД\n07:00  Корт №1 — 3400₽',
    ]


def test_courts_explains_bad_date_without_calling_api():
    service = FakeService()

    replies = send(CourtsBot(service, OWNER).courts, OWNER, ['завтра'])

    assert service.days == []
    assert replies == ['Не понял дату «завтра». Формат: /courts 2026-12-12']


def test_courts_reports_api_error():
    service = FakeService(error=ApiError('1C: Сервер временно не доступен'))

    replies = send(CourtsBot(service, OWNER).courts, OWNER, ['2026-12-12'])

    assert replies[-1] == 'Не удалось получить расписание: 1C: Сервер временно не доступен\nПопробуй позже.'


@pytest.mark.parametrize('command', ['courts', 'help'])
def test_stranger_is_denied(command):
    service = FakeService()

    replies = send(getattr(CourtsBot(service, OWNER), command), STRANGER, ['2026-12-12'])

    assert replies == [DENIED]
    assert service.days == []


def test_help_for_owner():
    [reply] = send(CourtsBot(FakeService(), OWNER).help, OWNER)

    assert '/courts' in reply


def test_courts_logs_the_check(caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')

    send(CourtsBot(FakeService(slots=[slot(HARD, 'Корт №1', 7)]), OWNER).courts, OWNER, ['2026-12-12'])

    assert [r.getMessage().split(' за ')[0] for r in caplog.records] == [
        '/courts 2026-12-12: проверяю',
        '/courts 2026-12-12: 1 слотов',
    ]


def test_courts_logs_api_error_as_warning(caplog):
    service = FakeService(error=ApiError('1C: Сервер временно не доступен'))

    send(CourtsBot(service, OWNER).courts, OWNER, ['2026-12-12'])

    [warning] = [r for r in caplog.records if r.levelname == 'WARNING']
    assert 'Сервер временно не доступен' in warning.getMessage()


def test_refusal_is_logged_without_telegram_id(caplog):
    caplog.set_level(logging.INFO, logger='tennis_booking')

    send(CourtsBot(FakeService(), OWNER).courts, STRANGER, ['2026-12-12'])

    assert 'Отказ чужому чату' in caplog.text
    assert str(STRANGER) not in caplog.text


def test_unhandled_error_is_logged_with_traceback_and_reported_to_user(caplog):
    try:
        raise RuntimeError('сломалось внутри')
    except RuntimeError as error:
        failure = error

    replies = send(CourtsBot(FakeService(), OWNER).on_error, OWNER, error=failure)

    [record] = caplog.records
    assert record.levelname == 'ERROR' and record.exc_info[1] is failure
    assert replies == [FAILED]
