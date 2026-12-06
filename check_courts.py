#!/usr/bin/env python3
"""CLI: свободные корты ТЦ «Спартак». Параметры — в --help, устройство API — в docs/api.md."""
import argparse
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from api_client import ApiError, collect_slots, slot_key
from config import telegram_settings


STATE_FILE = Path(__file__).with_name('.seen_slots.json')
WEEKDAYS = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс']
TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов


def apply_filters(slots, args):
    now = datetime.now()
    result = []
    for slot in slots:
        dt = datetime.strptime(slot['date_time'], '%Y-%m-%d %H:%M')
        if args.time_from is not None and dt.time() < args.time_from:
            continue
        if args.time_to is not None and dt.time() > args.time_to:
            continue
        if args.weekdays is not None and dt.weekday() not in args.weekdays:
            continue
        if dt < now:
            continue
        result.append(slot)
    return result


def format_slots(slots):
    if not slots:
        return 'Свободных слотов нет.'
    lines, current_day = [], None
    for slot in slots:
        dt = datetime.strptime(slot['date_time'], '%Y-%m-%d %H:%M')
        day = f"{dt:%d.%m} ({WEEKDAYS[dt.weekday()]})"
        if day != current_day:
            lines.append(f"\n{day}")
            current_day = day
        lines.append(f"  {dt:%H:%M}  {slot['club']:<24} {slot['court']:<9} {slot['price']}₽")
    return '\n'.join(lines).lstrip('\n')


def load_seen():
    try:
        return set(json.loads(STATE_FILE.read_text()))
    except (FileNotFoundError, ValueError):
        return set()


def save_seen(slots):
    STATE_FILE.write_text(json.dumps(sorted(slot_key(s) for s in slots)))


def split_message(text):
    chunks, current = [], ''
    for line in text.split('\n'):
        candidate = f'{current}\n{line}' if current else line
        if current and len(candidate.encode('utf-16-le')) > 2 * TELEGRAM_LIMIT:
            chunks.append(current)
            current = line
        else:
            current = candidate
    chunks.append(current)
    return chunks


def notify_telegram(token, chat_id, text):
    for chunk in split_message(text):
        data = urllib.parse.urlencode({'chat_id': chat_id, 'text': chunk}).encode()
        with urllib.request.urlopen(f'https://api.telegram.org/bot{token}/sendMessage', data=data, timeout=30):
            pass


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('должно быть не меньше 1')
    return number


def hhmm(value):
    return datetime.strptime(value, '%H:%M').time()


def parse_args():
    parser = argparse.ArgumentParser(description='Свободные корты ТЦ «Спартак»')
    parser.add_argument('--weeks', type=positive_int, default=4, help='сколько недель вперёд смотреть (по умолчанию 4)')
    parser.add_argument('--surface', help='фильтр по названию клуба: хард, грунт, открытые')
    parser.add_argument('--from', dest='time_from', type=hhmm, help='не раньше этого времени, HH:MM')
    parser.add_argument('--to', dest='time_to', type=hhmm, help='не позже этого времени начала, HH:MM')
    parser.add_argument('--weekdays', type=lambda v: {int(d) for d in v.split(',')},
                        help='дни недели через запятую, 0 = пн … 6 = вс')
    parser.add_argument('--json', action='store_true', help='вывести JSON вместо таблицы')
    parser.add_argument('--only-new', action='store_true', help=f'показывать только слоты, которых не было в прошлый запуск ({STATE_FILE.name})')
    parser.add_argument('--telegram-token', help='токен бота для уведомлений в Telegram (или env TG_TOKEN)')
    parser.add_argument('--telegram-chat', help='chat_id для Telegram (или env TG_CHAT_ID)')
    return parser.parse_args()


def main():
    args = parse_args()
    env_token, env_chat = telegram_settings()
    tg_token = args.telegram_token or env_token
    tg_chat = args.telegram_chat or env_chat

    def notify(text):
        if tg_token and tg_chat:
            notify_telegram(tg_token, tg_chat, text)

    log = lambda *a: print(*a, file=sys.stderr)
    log(f"[{datetime.now():%Y-%m-%d %H:%M}] Проверяю корты на {args.weeks} нед. вперёд…")
    try:
        slots = apply_filters(collect_slots(args.weeks, args.surface, log), args)
    except (ApiError, OSError, ValueError, RuntimeError) as e:
        log(f'Ошибка: {e}')
        notify(f'🎾 Корты Спартак: ошибка проверки\n\n{e}')
        return 1

    shown = slots
    if args.only_new:
        seen = load_seen()
        shown = [s for s in slots if slot_key(s) not in seen]

    if args.json:
        print(json.dumps(shown, ensure_ascii=False, indent=2))
    elif args.only_new and not shown:
        print('Новых свободных слотов нет.')
    else:
        print(format_slots(shown))

    if shown:
        summary = f"{len(shown)} {'новых ' if args.only_new else ''}свободных слотов"
        notify(f'🎾 Корты Спартак — {summary}\n\n{format_slots(shown)}\n\nhttps://tenniscentre-spartak.ru/arenda/')
    if args.only_new:
        save_seen(slots)
    return 0


if __name__ == '__main__':
    sys.exit(main())
