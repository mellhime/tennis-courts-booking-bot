"""Тексты бота: справка и отказы, разбор даты из /courts, слоты дня, /status. Без Telegram и без состояния."""

import string
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from tennis_booking.models import MonthCheck, Slot
from tennis_booking.storage import User, UserStatus

TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов
WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
HELP = (
    'Свободные корты ТЦ «Спартак» по самому дешёвому тарифу клуба. Раз в час проверяю следующий месяц '
    'и пишу, когда открылась запись.\n\n'
    '/courts ГГГГ-ММ-ДД — свободные корты на дату до конца следующего месяца, например /courts 2026-12-12. '
    'Ответ — обычно до полуминуты.\n'
    '/status — слежу ли за записью на следующий месяц и чем кончилась последняя проверка.\n'
    '/help — эта справка.'
)
OWNER_HELP = HELP + '\n/users — пользователи бота, блокировка и разблокировка.'
DENIED = 'Доступ к боту закрыт.'
START_FIRST = 'Чтобы пользоваться ботом, отправь /start.'
FAILED = 'Что-то сломалось, попробуй ещё раз.'
USER_STATUSES = {
    UserStatus.ACTIVE: 'активен',
    UserStatus.BLOCKED: 'заблокирован',
    UserStatus.LEFT: 'выбыл (заблокировал бота)',
}
EDGE_CHARS = string.punctuation + '«»“”„'  # случайные точки, запятые и кавычки вокруг даты


@dataclass(frozen=True)
class WatchAttempt:
    """Последняя проверка месяца, для /status; живёт в памяти — после рестарта первая проверка идёт сразу."""

    at: datetime
    month: date
    error: str | None  # None — проверка прошла, слотов нет (открытый месяц виден по уведомлению в Storage)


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
    last = last_bookable_day(today)
    if day > last:  # каждая такая дата — 15 запросов к API впустую
        raise ValueError(f'Дальше {last:%d.%m.%Y} запись не открывается.')
    return day


def last_bookable_day(today: date) -> date:
    """Последний день следующего месяца: запись открывают на месяц вперёд."""
    month_after_next = (today.replace(day=1) + timedelta(days=62)).replace(day=1)  # два месяца — от 59 до 62 дней
    return month_after_next - timedelta(days=1)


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


def format_status(month: date, notified_at: datetime | None, undelivered: bool, last: WatchAttempt | None) -> str:
    """Ответ /status: `month` — что проверяется, `last` — последняя проверка этого процесса.

    `notified_at` — когда бот увидел, что запись открыта; `undelivered` — уведомление этому чату ещё не ушло.
    """
    if notified_at:
        text = f'Запись на {month:%m.%Y} открыта — заметил {notified_at:%d.%m %H:%M}.'
        return text + ('\nУведомление тебе не ушло, повторю через час.' if undelivered else '')
    lines = [f'Слежу за записью на {month:%m.%Y}, проверяю раз в час.']
    if last is None or last.month != month:
        lines.append('Проверка идёт, результата ещё нет.')
    elif last.error:
        lines.append(f'Последняя проверка {last.at:%d.%m %H:%M} не удалась: {last.error}')
    else:
        lines.append(f'Последняя проверка {last.at:%d.%m %H:%M}: свободных слотов нет.')
    return '\n'.join(lines)


def format_users(users: list[User]) -> str:
    """Ответ /users для владельца: кто пользуется ботом. Кнопки блокировки — в bot/access.py."""
    if not users:
        return 'Пользователей пока нет.'
    active = sum(user.status is UserStatus.ACTIVE for user in users)
    lines = [f'Пользователей: {len(users)}, активных: {active}.']
    lines += [
        f'{n}. {user.name} — {USER_STATUSES[user.status]}, с {user.joined_at:%d.%m.%Y}'
        for n, user in enumerate(users, start=1)
    ]
    return '\n'.join(lines)
