from dataclasses import replace
from datetime import date, datetime
from html.parser import HTMLParser

import pytest

from tennis_booking.bot_messages import (
    ERROR_DETAIL_LIMIT,
    HELP,
    OWNER_HELP,
    TELEGRAM_LIMIT,
    USERS_PER_PAGE,
    ClubWatch,
    VenueDay,
    WatchAttempt,
    error_details,
    format_already_watching,
    format_checks_failing,
    format_checks_recovered,
    format_day,
    format_lunda_open,
    format_month_open,
    format_new_slots,
    format_not_watching,
    format_status,
    format_unwatched,
    format_users,
    format_watch_added,
    format_watch_limit,
    parse_courts,
    split_message,
)
from tennis_booking.models import Club, MonthCheck, Venue
from tennis_booking.sources import ApiError
from tennis_booking.sources.lunda.booking import booking_url as lunda_url
from tennis_booking.sources.reservi.booking import booking_url as spartak_url
from tennis_booking.storage import User, UserStatus
from tests.bot.helpers import DAY, HARD, JANUARY, STADIUM, slot

TODAY = date(2026, 12, 7)
CLAY = Club(id='clay', title='КРЫТЫЕ КОРТЫ ГРУНТ')


@pytest.mark.parametrize(
    ('args', 'venue', 'day'),
    [
        (['2026-12-12'], None, DAY),
        (['«2026-12-12»'], None, DAY),
        (['"2026-12-12",'], None, DAY),
        (['spartak', '2026-12-12'], Venue.SPARTAK, DAY),
        (['Lunda', '2026-12-12'], Venue.LUNDA, DAY),
        (['lunda,', '2026-12-12'], Venue.LUNDA, DAY),
        (['2027-03-01'], None, date(2027, 3, 1)),  # открыта ли запись, решает клуб
        ([], None, None),  # без даты — календарь
        (['Lunda'], Venue.LUNDA, None),
    ],
)
def test_parse_courts(args, venue, day):
    assert parse_courts(args, today=TODAY) == (venue, day)


@pytest.mark.parametrize(
    ('args', 'error'),
    [
        (['lunda', '2026-12-12', 'вечер'], 'Формат: /courts'),
        (['2026-12-12', 'lunda'], 'Формат: /courts'),
        (['12.12'], 'Не понял дату «12.12»'),
        (['luna', '2026-12-12'], 'Не знаю клуб «luna». Клубы: spartak, lunda.'),
        (['2026-12-06'], '06.12.2026 уже прошло'),
    ],
)
def test_parse_courts_rejects_bad_input(args, error):
    with pytest.raises(ValueError, match=error):
        parse_courts(args, today=TODAY)


def test_format_day_has_a_section_per_venue_with_slots_by_club():
    spartak = [slot(CLAY, 'Корт №2', 7, 3600), slot(HARD, 'Корт №1', 7), slot(CLAY, 'Корт №1', 22, 2900)]
    lunda = [slot(STADIUM, 'Крытые парные корты', 8, 2500)]

    assert format_day(DAY, [VenueDay(Venue.SPARTAK, spartak), VenueDay(Venue.LUNDA, lunda)]) == (
        '12.12 (сб)\n'
        '\n'
        'Спартак, свободных слотов: 3\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ГРУНТ · до N человек\n'
        '<a href="https://tenniscentre-spartak.ru/arenda/#club_id=clay&amp;type=rent&amp;service_id=clay-small'
        '&amp;show_type=day&amp;day=2026-12-12">Забронировать</a>\n'
        '07:00  Корт №2 — 3600₽\n'
        '22:00  Корт №1 — 2900₽\n'
        '\n'
        'КРЫТЫЕ КОРТЫ ХАРД · до N человек\n'
        '<a href="https://tenniscentre-spartak.ru/arenda/#club_id=hard&amp;type=rent&amp;service_id=hard-small'
        '&amp;show_type=day&amp;day=2026-12-12">Забронировать</a>\n'
        '07:00  Корт №1 — 3400₽\n'
        '\n'
        'Связист, свободных слотов: 1\n'
        '\n'
        'Стадион «Связист» · до N человек\n'
        '<a href="https://app.lundapadel.ru/create-booking-web?preferredClubs=stadium&amp;sportType=TENNIS">'
        'Забронировать</a>\n'
        '08:00  Крытые парные корты — 2500₽'
    )


@pytest.mark.parametrize(
    ('venue', 'section'),
    [
        (Venue.SPARTAK, 'Спартак: свободных кортов нет — всё занято или запись ещё не открыта.'),
        (Venue.LUNDA, 'Связист: свободных кортов нет — всё занято.'),  # день за maxDate — closed_after
    ],
)
def test_format_day_without_slots_names_only_possible_reasons(venue, section):
    assert format_day(DAY, [VenueDay(venue, [])]) == f'12.12 (сб)\n\n{section}'


def test_format_day_says_after_which_day_booking_is_not_open():
    venues = [
        VenueDay(Venue.SPARTAK, [slot(HARD, 'Корт №1', 7)]),
        VenueDay(Venue.LUNDA, [], closed_after=date(2026, 12, 31)),
    ]

    assert format_day(DAY, venues).endswith('\n\nСвязист: запись пока не открыта дальше 31.12.2026.')


def test_format_day_shows_the_venue_that_failed_next_to_the_other():
    venues = [VenueDay(Venue.SPARTAK, []), VenueDay(Venue.LUNDA, [], failed=True)]

    assert format_day(DAY, venues) == (
        '12.12 (сб)\n'
        '\n'
        'Спартак: свободных кортов нет — всё занято или запись ещё не открыта.\n'
        '\n'
        'Связист: не удалось получить расписание, попробуй позже.'
    )


def test_format_month_open():
    first_slot = slot(HARD, 'Корт №1', 10, day=date(2027, 1, 3))

    assert format_month_open(MonthCheck(month=JANUARY, first_slot=first_slot)) == (
        'Спартак: открылась запись на 01.2027.\n'
        'Первый найденный свободный слот: 03.01 (вс) 10:00, КРЫТЫЕ КОРТЫ ХАРД, Корт №1 — 3400₽ (до N человек)'
    )


def test_format_lunda_open():
    assert format_lunda_open(JANUARY, date(2027, 1, 31)) == 'Связист: открылась запись на 01.2027 — до 31.01.'


def test_format_new_slots_groups_them_like_courts():
    slots = [slot(CLAY, 'Корт №2', 7, 3600), slot(HARD, 'Корт №1', 8), slot(CLAY, 'Корт №1', 22, 2900)]

    text = format_new_slots(Venue.SPARTAK, DAY, slots)

    header, sections = text.split('\n', 1)
    assert header == 'Спартак, 12.12 (сб): освободились корты'
    assert format_day(DAY, [VenueDay(Venue.SPARTAK, slots)]).endswith(f'свободных слотов: 3\n{sections}')
    assert sections.count('>Забронировать</a>') == 2


def test_format_new_slots_of_lunda_has_a_booking_link_and_escapes_titles():
    club = Club(id='stadium', title='Корты <b>&')

    assert format_new_slots(Venue.LUNDA, DAY, [slot(club, 'Крытые <одиночные>', 8, 2500)]) == (
        'Связист, 12.12 (сб): освободились корты\n'
        '\n'
        'Корты &lt;b&gt;&amp; · до N человек\n'
        '<a href="https://app.lundapadel.ru/create-booking-web?preferredClubs=stadium&amp;sportType=TENNIS">'
        'Забронировать</a>\n'
        '08:00  Крытые &lt;одиночные&gt; — 2500₽'
    )


def test_split_message_keeps_lines_and_limit():
    text = '\n'.join(f'{n:03} — строка с кириллицей' for n in range(500))

    chunks = split_message(text)

    assert len(chunks) > 1
    assert all(len(chunk.encode('utf-16-le')) <= 2 * TELEGRAM_LIMIT for chunk in chunks)
    assert '\n'.join(chunks) == text


class Html(HTMLParser):
    """Разметка сообщения глазами Telegram: `shown` — видимый текст, `tags` — теги по порядку, `links` — адреса."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.shown = ''
        self.tags: list[str] = []
        self.links: list[str | None] = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.links.append(dict(attrs).get('href'))

    def handle_endtag(self, tag: str) -> None:
        self.tags.append(f'/{tag}')

    def handle_data(self, data: str) -> None:
        self.shown += data


def test_format_day_links_to_booking_under_every_club():
    clay, hard = slot(CLAY, 'Корт №2', 7), slot(HARD, 'Корт №1', 7)
    lunda = slot(STADIUM, 'Крытые парные корты', 8)
    text = format_day(DAY, [VenueDay(Venue.SPARTAK, [hard, clay, clay]), VenueDay(Venue.LUNDA, [lunda])])

    message = Html(text)

    assert message.links == [spartak_url(clay.court, DAY), spartak_url(hard.court, DAY), lunda_url(STADIUM)]
    lines = message.shown.split('\n')
    assert [lines[n - 1] for n, line in enumerate(lines) if line == 'Забронировать'] == [
        'КРЫТЫЕ КОРТЫ ГРУНТ · до N человек',
        'КРЫТЫЕ КОРТЫ ХАРД · до N человек',
        'Стадион «Связист» · до N человек',
    ]


@pytest.mark.parametrize('venue', list(Venue))
def test_format_day_shows_markup_in_api_titles_as_text(venue):
    first = slot(Club(id='x', title='Клуб <b>&'), 'Корт <i>&amp;', 7)
    tariff = replace(first.court.service, title='до 4 <a href="x">&')
    text = format_day(DAY, [VenueDay(venue, [replace(first, court=replace(first.court, service=tariff))])])

    message = Html(text)

    assert message.tags == ['a', '/a']
    assert 'Клуб <b>& · до 4 <a href="x">&\n' in message.shown
    assert message.shown.endswith('07:00  Корт <i>&amp; — 3400₽')


def test_long_day_is_split_without_breaking_links():
    link = f'<a href="{spartak_url(slot(HARD, "", 7).court, DAY).replace("&", "&amp;")}">Забронировать</a>'
    moved_whole = 0  # сколько раз граница сообщения пришлась на ссылку второго клуба
    for shift in range(400):
        slots = [
            slot(CLAY, 'я' * shift, 7),
            *[slot(CLAY, 'Корт №1', 7)] * 150,
            *[slot(HARD, 'Корт №1', 7)] * 160,
        ]
        text = format_day(DAY, [VenueDay(Venue.SPARTAK, slots)])

        chunks = split_message(text)

        assert len(chunks) > 1
        # пустая строка на границе сообщений пропадает
        assert [line for chunk in chunks for line in chunk.split('\n') if line] == [x for x in text.split('\n') if x]
        assert all(len(chunk.encode('utf-16-le')) <= 2 * TELEGRAM_LIMIT for chunk in chunks)
        assert sum(chunk.split('\n').count(link) for chunk in chunks) == 1
        assert all(Html(chunk).tags == ['a', '/a'] * chunk.count('Забронировать') for chunk in chunks)
        moved_whole += any(chunk.startswith(link) for chunk in chunks)
    assert moved_whole == len(link) + 1  # граница прошла через каждый символ ссылки


NOTICED = datetime(2026, 12, 21, 14, 5)
CHECKED = datetime(2026, 12, 20, 10, 3)


@pytest.mark.parametrize(
    ('club', 'line'),
    [
        (ClubWatch(Venue.SPARTAK, NOTICED, False, None), 'Спартак: открыта — заметил 21.12 14:05.'),
        (
            ClubWatch(Venue.LUNDA, NOTICED, True, None),
            'Связист: открыта — заметил 21.12 14:05. Уведомление тебе не ушло, повторю через час.',
        ),
        (ClubWatch(Venue.SPARTAK, None, False, None), 'Спартак: проверяю раз в час, результата ещё нет.'),
        (
            ClubWatch(Venue.LUNDA, None, False, WatchAttempt(at=CHECKED, month=JANUARY, error=None)),
            'Связист: проверяю раз в час, последняя проверка 20.12 10:03 — ещё не открыта.',
        ),
        (
            ClubWatch(Venue.SPARTAK, None, False, WatchAttempt(CHECKED, JANUARY, '1C: Сервер временно не доступен')),
            'Спартак: проверяю раз в час, последняя проверка 20.12 10:03 не удалась: 1C: Сервер временно не доступен',
        ),
        (  # проверка прошлого месяца к текущему не относится
            ClubWatch(Venue.SPARTAK, None, False, WatchAttempt(at=CHECKED, month=date(2026, 12, 1), error=None)),
            'Спартак: проверяю раз в час, результата ещё нет.',
        ),
    ],
)
def test_format_status_line_of_a_club(club, line):
    assert format_status(JANUARY, [club], details=True) == f'Запись на 01.2027:\n{line}'


def test_format_status_without_details_only_says_that_the_check_failed():
    club = ClubWatch(Venue.SPARTAK, None, False, WatchAttempt(CHECKED, JANUARY, '1C: Сервер временно не доступен'))

    assert format_status(JANUARY, [club], details=False) == (
        'Запись на 01.2027:\nСпартак: проверяю раз в час, последняя проверка 20.12 10:03 не удалась.'
    )


@pytest.mark.parametrize(
    ('error', 'details'),
    [
        (ApiError('«Связист» ответил HTTP 502'), '«Связист» ответил HTTP 502'),
        (TimeoutError(), 'TimeoutError'),  # без текста
        (ApiError('я' * ERROR_DETAIL_LIMIT), 'я' * ERROR_DETAIL_LIMIT),
        (ApiError('я' * (ERROR_DETAIL_LIMIT + 1)), 'я' * ERROR_DETAIL_LIMIT + '…'),
    ],
)
def test_error_details(error, details):
    assert error_details(error) == details


FAKE_KEY = 'fake-key-0123456789'


@pytest.mark.parametrize('name', ['TG_TOKEN', 'API_KEY', 'LUNDA_SALT'])
def test_error_details_mask_secrets(monkeypatch, name):
    monkeypatch.setenv(name, FAKE_KEY)

    assert error_details(ApiError(f'ключ {FAKE_KEY} не подошёл')) == 'ключ *** не подошёл'


@pytest.mark.parametrize('visible', range(1, len(FAKE_KEY)))  # сколько символов ключа влезло бы до обрезки
def test_error_details_mask_a_secret_on_the_cut(monkeypatch, visible):
    monkeypatch.setenv('API_KEY', FAKE_KEY)
    start = 'я' * (ERROR_DETAIL_LIMIT - visible)

    details = error_details(ApiError(f'{start}{FAKE_KEY}{"ю" * 50}'))

    assert details == f'{start}***{"ю" * 50}'[:ERROR_DETAIL_LIMIT] + '…'


@pytest.mark.parametrize(('venue', 'title'), [(Venue.SPARTAK, 'Спартак'), (Venue.LUNDA, 'Связист')])
def test_format_checks_failing_and_recovered(venue, title):
    assert format_checks_failing(venue, CHECKED, 3, '1C: Сервер временно не доступен') == (
        f'{title}: проверка записи не проходит с 20.12 10:03, сбоев подряд: 3.\n'
        'Последняя ошибка: 1C: Сервер временно не доступен\n'
        'Подробнее — /status'
    )
    assert format_checks_recovered(venue) == f'{title}: проверка записи снова проходит.'


def test_format_status_has_a_line_per_club():
    clubs = [ClubWatch(Venue.SPARTAK, NOTICED, False, None), ClubWatch(Venue.LUNDA, None, False, None)]

    assert format_status(JANUARY, clubs, details=False) == (
        'Запись на 01.2027:\nСпартак: открыта — заметил 21.12 14:05.\nСвязист: проверяю раз в час, результата ещё нет.'
    )


def test_format_users():
    users = [
        User(chat_id=1, name='Аня (@anya)', status=UserStatus.ACTIVE, joined_at=datetime(2026, 12, 11, 18, 30)),
        User(chat_id=2, name='Боря', status=UserStatus.BLOCKED, joined_at=datetime(2026, 12, 12, 9, 0)),
        User(chat_id=3, name='Вика', status=UserStatus.LEFT, joined_at=datetime(2026, 12, 12, 10, 0)),
    ]

    assert format_users(users, 0) == (
        'Пользователей: 3, активных: 1.\n'
        '1. Аня (@anya) — активен, с 11.12.2026\n'
        '2. Боря — заблокирован, с 12.12.2026\n'
        '3. Вика — выбыл (заблокировал бота), с 12.12.2026'
    )


def test_format_users_without_users():
    assert format_users([], 0) == 'Пользователей пока нет.'


def test_format_users_pages_number_users_through_the_list():
    users = [
        User(chat_id=n, name=f'Игрок {n}', status=UserStatus.ACTIVE, joined_at=datetime(2026, 12, 11))
        for n in range(1, 2 * USERS_PER_PAGE + 2)
    ]

    pages = [format_users(users, page).splitlines() for page in range(3)]

    assert [page[0] for page in pages] == [f'Пользователей: 31, активных: 31. Страница {n} из 3.' for n in (1, 2, 3)]
    assert pages[1][1] == '16. Игрок 16 — активен, с 11.12.2026'
    assert pages[2][1:] == ['31. Игрок 31 — активен, с 11.12.2026']


def test_format_users_page_with_the_longest_names_fits_in_a_message():
    part = '🎾' * 25 + 'Я' * 39  # имя и фамилия в Telegram — до 64 символов, username — до 32
    name = f'{part} {part} (@{"a" * 32})'
    users = [
        User(chat_id=n, name=name, status=UserStatus.LEFT, joined_at=datetime(2026, 12, 11))
        for n in range(10_000, 10_000 + 2 * USERS_PER_PAGE)
    ]

    assert len(format_users(users, 1).encode('utf-16-le')) <= 2 * TELEGRAM_LIMIT


def test_watch_confirmation_names_the_day_the_clubs_and_the_end():
    assert format_watch_added(date(2027, 1, 15), [Venue.SPARTAK, Venue.LUNDA]) == (
        'Слежу за кортами на 15.01 (пт): Спартак, Связист. Напишу, когда освободится корт. '
        'Слежение кончится после 15.01.'
    )


def test_other_answers_to_the_watch_button():
    assert format_already_watching(date(2027, 1, 15)) == 'Уже слежу за 15.01.'
    assert format_watch_limit(3) == 'Слежу уже за 3 датами — больше нельзя. Снять слежение можно в «Статусе».'


@pytest.mark.parametrize('text', [HELP, OWNER_HELP])
def test_help_tells_about_watching_a_day(text):
    [line] = [line for line in text.split('\n') if '«Следить за кортами на эту дату»' in line]
    assert 'раз в полчаса' in line


def test_answers_to_the_unwatch_button():
    assert format_unwatched(date(2027, 1, 15)) == 'Больше не слежу за 15.01.'
    assert format_not_watching(date(2027, 1, 15)) == 'Уже не слежу за 15.01.'


def test_format_status_lists_watched_days_after_the_month():
    club = ClubWatch(Venue.SPARTAK, None, False, None)
    watches = {date(2027, 1, 14): [Venue.SPARTAK, Venue.LUNDA], date(2027, 1, 20): [Venue.LUNDA]}

    assert format_status(JANUARY, [club], details=False, watches=watches) == (
        'Запись на 01.2027:\nСпартак: проверяю раз в час, результата ещё нет.\n\n'
        'Слежу за датами:\n14.01 (чт) — Спартак, Связист\n20.01 (ср) — Связист'
    )
    assert 'Слежу за датами' not in format_status(JANUARY, [club], details=False, watches={})


@pytest.mark.parametrize('text', [HELP, OWNER_HELP])
def test_help_says_that_status_lists_watched_days(text):
    [status] = [line for line in text.splitlines() if line.startswith('«Статус»')]
    assert 'за какими датами слежу' in status
