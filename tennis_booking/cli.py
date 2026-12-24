"""CLI для ручной проверки: свободные корты на дату во всех клубах и открыта ли запись на месяц в «Спартаке».

Параметры — в --help.
"""

import argparse
import json
import sys
from datetime import date, datetime

from tennis_booking.bot_messages import day_title
from tennis_booking.config import api_settings, configure_logging, load_env_file, lunda_settings
from tennis_booking.dates import moscow_now
from tennis_booking.models import MonthCheck, Slot
from tennis_booking.sources import ApiError, DayPassed, NotOpenYet, Source
from tennis_booking.sources.lunda.api import LundaApi
from tennis_booking.sources.lunda.source import LundaSource
from tennis_booking.sources.reservi.api import CalendarApi
from tennis_booking.sources.reservi.source import ReserviSource


def format_day(day: date, slots: list[Slot]) -> str:
    header = day_title(day)
    if not slots:
        return f'{header}: свободных слотов нет.'
    lines = [
        f'{slot.starts_at:%H:%M}  {slot.court.club.title:<24} {slot.court.title:<22} {slot.price}₽' for slot in slots
    ]
    return '\n'.join([f'{header}: {len(slots)} свободных слотов', *lines])


def format_month(result: MonthCheck) -> str:
    if not result.is_open:
        return f'{result.month:%m.%Y}: свободных слотов нет, запись не открыта или всё занято.'
    slot = result.first_slot
    return (
        f'{result.month:%m.%Y}: запись открыта. Первый найденный слот — {slot.starts_at:%d.%m %H:%M}, '
        f'{slot.court.club.title}, {slot.court.title}, {slot.price}₽'
    )


def month_check_dict(result: MonthCheck) -> dict[str, object]:
    return {
        'month': f'{result.month:%Y-%m}',
        'is_open': result.is_open,
        'first_slot': result.first_slot.to_dict() if result.first_slot else None,
    }


def slots_on(day: date, sources: dict[str, Source]) -> tuple[list[Slot], bool]:
    """Слоты всех источников по времени и ответили ли все источники.

    Источник, где запись на `day` ещё не открыта или API не ответило, — заметкой в stderr, остальные всё равно
    показываем, как бот в `/courts`.
    """
    slots: list[Slot] = []
    answered = True
    for name, source in sources.items():
        try:
            slots += source.slots_on(day)
        except NotOpenYet as closed:
            print(f'{name}: {closed}', file=sys.stderr)
        except (ApiError, OSError) as error:
            print(f'{name}: ошибка: {error}', file=sys.stderr)
            answered = False
    return sorted(slots, key=lambda slot: slot.starts_at), answered


def iso_day(value: str) -> date:
    """Тип аргумента: ArgumentTypeError argparse печатает как есть, иначе в ошибке видно имя функции."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'нужна дата YYYY-MM-DD, получено {value!r}') from None


def year_month(value: str) -> date:
    try:
        return datetime.strptime(value, '%Y-%m').date()
    except ValueError:
        raise argparse.ArgumentTypeError(f'нужен месяц YYYY-MM, получено {value!r}') from None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Свободные корты ТЦ «Спартак» и стадиона «Связист» (Lunda) по самому дешёвому тарифу'
    )
    parser.add_argument('--json', action='store_true', help='вывести JSON вместо текста')
    commands = parser.add_subparsers(dest='command', required=True)
    day = commands.add_parser('day', help='свободные слоты на дату во всех клубах')
    day.add_argument('day', type=iso_day, help='дата, YYYY-MM-DD')
    month = commands.add_parser(
        'month', help='открыта ли запись на месяц в «Спартаке»: есть ли в нём хоть один свободный слот'
    )
    month.add_argument('month', type=year_month, help='месяц, YYYY-MM')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file()
    configure_logging()
    print(f'[{moscow_now():%Y-%m-%d %H:%M} МСК] Проверяю…', file=sys.stderr)
    answered = True  # False — какой-то клуб не ответил: показываем остальные, но код возврата 1
    try:
        reservi = ReserviSource(CalendarApi(api_settings()))
        if args.command == 'day':
            slots, answered = slots_on(args.day, {'Спартак': reservi, 'Lunda': LundaSource(LundaApi(lunda_settings()))})
            output = [slot.to_dict() for slot in slots] if args.json else format_day(args.day, slots)
        else:
            result = reservi.check_month(args.month)
            output = month_check_dict(result) if args.json else format_month(result)
    except (ApiError, DayPassed, OSError, ValueError, RuntimeError) as e:
        print(f'Ошибка: {e}', file=sys.stderr)
        return 1

    print(json.dumps(output, ensure_ascii=False, indent=2) if args.json else output)
    return 0 if answered else 1


if __name__ == '__main__':
    sys.exit(main())
