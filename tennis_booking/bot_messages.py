"""Тексты бота: справка и отказы, разбор /courts, слоты дня по клубам, /status. Без Telegram и без состояния."""

import math
import string
from dataclasses import dataclass
from datetime import date, datetime

from tennis_booking.models import MonthCheck, Slot, Venue
from tennis_booking.storage import User, UserStatus

TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов
# Строка /users — до ~215 символов: имя в Telegram до 129, @username до 32. Эмодзи в UTF-16 — две единицы, поэтому
# 15 самых длинных строк влезают в TELEGRAM_LIMIT, пока в каждом имени не больше ~50 эмодзи; больше — не рассчитываем
USERS_PER_PAGE = 15
WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
VENUE_TITLES = {Venue.SPARTAK: 'Спартак', Venue.LUNDA: 'Lunda'}
# Почему у площадки пустой день. Спартак открывает следующий месяц целиком в неизвестный день — до этого он пуст;
# у Lunda день за maxDate приходит как NotOpenYet, так что пустой — только занятый
NO_SLOTS = {Venue.SPARTAK: 'всё занято или запись ещё не открыта', Venue.LUNDA: 'всё занято'}
HELP = (
    'Свободные корты ТЦ «Спартак» и стадиона «Связист» (Lunda) по самому дешёвому тарифу. Раз в час проверяю '
    'следующий месяц в обоих клубах и пишу, когда открылась запись.\n\n'
    'Кнопки внизу:\n'
    '«Спартак», «Lunda» или «Любой клуб» — календарь, в нём выбери дату. Ответ — обычно до полуминуты.\n'
    '«Статус» — открылась ли запись на следующий месяц и чем кончилась последняя проверка.\n'
    '«Справка» — эта справка.'
)
OWNER_HELP = HELP + '\n\n/users — пользователи бота, блокировка и разблокировка.'
DENIED = 'Доступ к боту закрыт.'
START_FIRST = 'Чтобы пользоваться ботом, отправь /start.'
FAILED = 'Что-то сломалось, попробуй ещё раз.'
INTERNAL_ERROR = 'внутренняя ошибка'  # причина в разделе клуба, когда сломался не API, а сам бот
USER_STATUSES = {
    UserStatus.ACTIVE: 'активен',
    UserStatus.BLOCKED: 'заблокирован',
    UserStatus.LEFT: 'выбыл (заблокировал бота)',
}
EDGE_CHARS = string.punctuation + '«»“”„'  # случайные точки, запятые и кавычки вокруг даты


@dataclass(frozen=True)
class VenueDay:
    """Ответ площадки на /courts: свободные слоты, запись ещё не открыта или ошибка API."""

    venue: Venue
    slots: list[Slot]
    closed_after: date | None = None  # не None — запись на день ещё не открыта: дальше этого дня её нет
    error: str | None = None  # не None — расписание получить не удалось


@dataclass(frozen=True)
class WatchAttempt:
    """Последняя проверка месяца, для /status; живёт в памяти — после рестарта первая проверка идёт сразу."""

    at: datetime
    month: date
    error: str | None  # None — проверка прошла, запись не открыта (открытый месяц виден по уведомлению в Storage)


@dataclass(frozen=True)
class ClubWatch:
    """Слежение за следующим месяцем одного клуба, для /status."""

    venue: Venue
    notified_at: datetime | None  # когда бот увидел, что запись открыта
    undelivered: bool  # уведомление этому чату ещё не ушло
    last: WatchAttempt | None  # последняя проверка этого процесса


def parse_courts(args: list[str], today: date) -> tuple[Venue | None, date | None]:
    """Клуб (None — любой) и дата из аргументов /courts; без даты — None: её выберут в календаре.

    ValueError — с текстом для пользователя.
    """
    usage = ValueError('Формат: /courts, /courts lunda или /courts lunda 2026-12-12')
    words = [arg.strip(EDGE_CHARS) for arg in args]
    if not words:
        return None, None
    if len(words) > 2:
        raise usage
    *venue_arg, day_arg = words
    if day_arg.lower() in set(Venue):
        if venue_arg:  # дата стоит раньше клуба: подсказка, а не «не знаю клуб»
            raise usage
        return Venue(day_arg.lower()), None
    venue = None
    if venue_arg:
        try:
            venue = Venue(venue_arg[0].lower())
        except ValueError:
            raise ValueError(f'Не знаю клуб «{venue_arg[0]}». Клубы: {", ".join(Venue)}.') from None
    try:
        day = date.fromisoformat(day_arg)
    except ValueError:
        raise ValueError(f'Не понял дату «{day_arg}». Формат: /courts 2026-12-12') from None
    if day < today:
        raise ValueError(f'{day:%d.%m.%Y} уже прошло')
    return venue, day


def calendar_title(venue: Venue | None) -> str:
    """Текст над календарём /courts."""
    return f'{VENUE_TITLES[venue] if venue else "Оба клуба"}: выбери дату.'


def format_month_open(result: MonthCheck) -> str:
    slot = result.first_slot
    return (
        f'{VENUE_TITLES[Venue.SPARTAK]}: открылась запись на {result.month:%m.%Y}.\n'
        f'Первый найденный свободный слот: {day_title(slot.starts_at.date())} {slot.starts_at:%H:%M}, '
        f'{slot.court.club.title}, {slot.court.title} — {slot.price}₽ ({slot.court.service.title})\n'
        f'Все слоты на этот день: /courts {Venue.SPARTAK} {slot.starts_at:%Y-%m-%d}'
    )


def format_lunda_open(month: date, last_day: date) -> str:
    """У Lunda открытый месяц — её `maxDate` в нём: запись открыта до этого дня."""
    return (
        f'{VENUE_TITLES[Venue.LUNDA]}: открылась запись на {month:%m.%Y} — до {last_day:%d.%m}.\n'
        f'Выбери дату: /courts {Venue.LUNDA}'
    )


def day_title(day: date) -> str:
    return f'{day:%d.%m} ({WEEKDAYS[day.weekday()]})'


def format_day(day: date, venues: list[VenueDay]) -> str:
    """Ответ /courts: раздел на каждую площадку в порядке `venues`."""
    return '\n\n'.join([day_title(day), *map(format_venue_day, venues)])


def format_venue_day(result: VenueDay) -> str:
    """Раздел площадки: слоты по клубам, у клуба — его тариф; внутри клуба — в порядке `slots` (по времени)."""
    title = VENUE_TITLES[result.venue]
    if result.error is not None:
        return f'{title}: не удалось получить расписание ({result.error}), попробуй позже.'
    if result.closed_after is not None:
        return f'{title}: запись пока не открыта дальше {result.closed_after:%d.%m.%Y}.'
    if not result.slots:
        return f'{title}: свободных кортов нет — {NO_SLOTS[result.venue]}.'
    by_club: dict[str, list[Slot]] = {}
    for slot in result.slots:
        by_club.setdefault(slot.court.club.title, []).append(slot)
    lines = [f'{title}, свободных слотов: {len(result.slots)}']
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


def format_status(month: date, clubs: list[ClubWatch]) -> str:
    """Ответ /status: `month` — что проверяется, по строке на клуб."""
    lines = [f'Запись на {month:%m.%Y}:']
    for club in clubs:
        title, last = VENUE_TITLES[club.venue], club.last
        if club.notified_at:
            line = f'{title}: открыта — заметил {club.notified_at:%d.%m %H:%M}.'
            if club.undelivered:
                line += ' Уведомление тебе не ушло, повторю через час.'
        elif last is None or last.month != month:
            line = f'{title}: проверяю раз в час, результата ещё нет.'
        elif last.error:
            line = f'{title}: проверяю раз в час, последняя проверка {last.at:%d.%m %H:%M} не удалась: {last.error}'
        else:
            line = f'{title}: проверяю раз в час, последняя проверка {last.at:%d.%m %H:%M} — ещё не открыта.'
        lines.append(line)
    return '\n'.join(lines)


def users_pages(users: list[User]) -> int:
    return max(1, math.ceil(len(users) / USERS_PER_PAGE))


def users_page(users: list[User], page: int) -> list[User]:
    """Пользователи страницы `page` списка /users, страницы с 0."""
    return users[page * USERS_PER_PAGE : (page + 1) * USERS_PER_PAGE]


def format_users(users: list[User], page: int) -> str:
    """Страница ответа /users для владельца: кто пользуется ботом. Кнопки блокировки — в bot/access.py."""
    if not users:
        return 'Пользователей пока нет.'
    active = sum(user.status is UserStatus.ACTIVE for user in users)
    header = f'Пользователей: {len(users)}, активных: {active}.'
    if (pages := users_pages(users)) > 1:
        header += f' Страница {page + 1} из {pages}.'
    first = page * USERS_PER_PAGE + 1
    lines = [header] + [
        f'{n}. {user.name} — {USER_STATUSES[user.status]}, с {user.joined_at:%d.%m.%Y}'
        for n, user in enumerate(users_page(users, page), start=first)
    ]
    return '\n'.join(lines)
