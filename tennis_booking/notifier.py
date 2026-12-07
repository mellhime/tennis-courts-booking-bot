"""Отправка уведомлений в Telegram."""

import urllib.parse
import urllib.request

TELEGRAM_LIMIT = 4096  # лимит sendMessage; длину считаем в UTF-16 — это не меньше числа символов


def split_message(text: str) -> list[str]:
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


def send_telegram(token: str, chat_id: str, text: str) -> None:
    for chunk in split_message(text):
        data = urllib.parse.urlencode({'chat_id': chat_id, 'text': chunk}).encode()
        with urllib.request.urlopen(f'https://api.telegram.org/bot{token}/sendMessage', data=data, timeout=30):
            pass
