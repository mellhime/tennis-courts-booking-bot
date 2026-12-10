"""Тексты бота: справка и отказы, разбор даты из /courts, слоты дня, /status. Без Telegram и без состояния."""

import string
from dataclasses import dataclass
from datetime import date, datetime

from tennis_booking.models import MonthCheck, Slot

TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов
WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
HELP = (
    'Свободные корты ТЦ «Спартак» по самому дешёвому тарифу клуба. С 20-го числа раз в час проверяю следующий месяц '
    'и пишу, когда открылась запись.\n\n'
    '/courts ГГГГ-ММ-ДД — свободные корты на дату, например /courts 2026-12-12. Ответ — примерно через минуту.\n'
    '/status — слежу ли за записью на следующий месяц и чем кончилась последняя проверка.\n'
    '/help — эта справка.'
)
DENIED = 'Бот пока закрытый.'
FAILED = 'Что-то сломалось, попробуй ещё раз.'
EDGE_CHARS = string.punctuation + '«»“”„'  # случайные точки, запятые и кавычки вокруг даты


@dataclass(frozen=True)
class WatchAttempt:
    """Последняя проверка месяца, для /status; живёт в памяти — после рестарта первая проверка идёт сразу."""

    at: datetime
    month: date
    error: str | None  # None — проверка прошла, слотов нет (открытый месяц виден по уведомлению в Storage)
    first_slot: Slot | None = None  # слот нашёлся, но уведомление не ушло (`error`) — повтор через час


def parse_day(args: list[str], today: date) -> date:
    """Дата из аргументов /courts; ValueError — с текстом для пользователя."""
    if len(args) != 1:
        raise ValueError('Укажи дату: /courts 2026-12-12')
    try:
        day = date.fromisoformat(args[0].strip(EDGE_CHARS))
    except ValueError:
        raise ValueError(f'Не понял дату «{args[0]}». Формат: /courts 2026-12-12') from None
    if day < today:
        raise ValueError(f'{day:%d.%m.%Y} уже прошло')
    return day


def format_month_open(result: MonthCheck) -> str:
    slot = result.first_slot
    return (
        f'Открылась запись на {result.month:%m.%Y}.\n'
        f'Первый найденный свободный слот: {day_title(slot.starts_at.date())} {slot.starts_at:%H:%M}, '
        f'{slot.court.club.title}, {slot.court.title} — {slot.price}₽ ({slot.court.service.title})\n'
        f'Все слоты на этот день: /courts {slot.starts_at:%Y-%m-%d}'
    )


def day_title(day: date) -> str:
    return f'{day:%d.%m} ({WEEKDAYS[day.weekday()]})'


def format_day(day: date, slots: list[Slot]) -> str:
    """Слоты дня по клубам, у клуба — его тариф; внутри клуба — в порядке `slots` (по времени)."""
    if not slots:
        return f'{day_title(day)}: свободных кортов нет — всё занято или запись ещё не открыта.'
    by_club: dict[str, list[Slot]] = {}
    for slot in slots:
        by_club.setdefault(slot.court.club.title, []).append(slot)
    lines = [f'{day_title(day)}, свободных слотов: {len(slots)}']
    for club, club_slots in sorted(by_club.items()):
        lines += [
            '',
            f'{club} · {club_slots[0].court.service.title}',
            *(f'{slot.starts_at:%H:%M}  {slot.court.title} — {slot.price}₽' for slot in club_slots),
        ]
    return '\n'.join(lines)


def split_message(text: str) -> list[str]:
    """Режет текст по строкам на сообщения не длиннее лимита Telegram."""
    chunks: list[str] = []
    current = ''
    for line in text.split('\n'):
        candidate = f'{current}\n{line}' if current else line
        if current and len(candidate.encode('utf-16-le')) > 2 * TELEGRAM_LIMIT:
            chunks.append(current)
            current = line
        else:
            current = candidate
    chunks.append(current)
    return chunks


def format_status(month: date | None, notified_at: datetime | None, last: WatchAttempt | None, watch_from: date) -> str:
    """Ответ /status: `month` — что проверяется, `last` — последняя проверка этого процесса.

    `watch_from` — день, с которого начнётся слежение, когда `month` None (ещё рано).
    """
    if month is None:
        return f'Следующий месяц начну проверять {watch_from:%d.%m}.'
    if notified_at:
        return f'Запись на {month:%m.%Y} открыта, уведомление отправлено {notified_at:%d.%m %H:%M}.'
    lines = [f'Слежу за записью на {month:%m.%Y}, проверяю раз в час.']
    if last is None or last.month != month:
        lines.append('Проверка идёт, результата ещё нет.')
    elif last.first_slot:
        slot = last.first_slot
        lines.append(
            f'Проверка {last.at:%d.%m %H:%M} нашла свободный слот {day_title(slot.starts_at.date())} '
            f'{slot.starts_at:%H:%M} — запись открыта, но уведомление не ушло: {last.error}. Повторю через час.\n'
            f'Все слоты на этот день: /courts {slot.starts_at:%Y-%m-%d}'
        )
    elif last.error:
        lines.append(f'Последняя проверка {last.at:%d.%m %H:%M} не удалась: {last.error}')
    else:
        lines.append(f'Последняя проверка {last.at:%d.%m %H:%M}: свободных слотов нет.')
    return '\n'.join(lines)
