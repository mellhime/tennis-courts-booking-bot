"""Настройки из окружения и файла .env в корне проекта, настройка логов."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_DIR / '.env'
DB_FILE = PROJECT_DIR / 'courts-bot.sqlite3'  # состояние бота; в .gitignore — там бывают Telegram ID
LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'
QUIET_LOGGERS = ('httpx', 'httpcore', 'apscheduler')  # на INFO — каждый опрос Telegram и запуск задачи: шум
# Их значения заменяет на *** mask_secrets: во всех строках лога и в причине сбоя, которую видит владелец
SECRET_VARIABLES = ('TG_TOKEN', 'API_KEY', 'LUNDA_SALT')


@dataclass(frozen=True)
class ApiSettings:
    url: str
    key: str


@dataclass(frozen=True)
class LundaSettings:
    salt: str  # соль подписи запросов виджета
    club_id: str


@dataclass(frozen=True)
class TelegramSettings:
    token: str
    owner_chat_id: int  # владелец получает уведомления всегда, его нельзя заблокировать


def load_env_file() -> None:
    """Добавляет переменные из .env в окружение; уже заданные в окружении не перезаписываются."""
    load_dotenv(ENV_FILE)


def mask_secrets(text: str) -> str:
    """Текст, где значения SECRET_VARIABLES заменены на ***. Значения берутся из окружения при каждом вызове: при
    импорте модуля .env ещё не загружен."""
    for name in SECRET_VARIABLES:
        if secret := os.environ.get(name):
            text = text.replace(secret, '***')
    return text


class RedactingFormatter(logging.Formatter):
    """Маскирует секреты в готовой строке — вместе с трейсбеками и сообщениями сторонних библиотек.

    python-telegram-bot на DEBUG пишет URL API с токеном бота, поэтому маскировать надо всё, а не отдельные логгеры.
    """

    def format(self, record: logging.LogRecord) -> str:
        return mask_secrets(super().format(record))


def configure_logging() -> None:
    """Логи — в stderr (на VPS их собирает journald). Уровень — из LOG_LEVEL, по умолчанию INFO; вызывать после .env."""
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(LOG_FORMAT))
    logging.basicConfig(level=os.environ.get('LOG_LEVEL', 'INFO').upper(), handlers=[handler])
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def api_settings() -> ApiSettings:
    url = os.environ.get('API_URL')
    key = os.environ.get('API_KEY')
    if not url or not key:
        raise RuntimeError('API_URL и API_KEY должны быть заданы в .env или окружении')
    return ApiSettings(url=url, key=key)


def lunda_settings() -> LundaSettings:
    salt = os.environ.get('LUNDA_SALT')
    club_id = os.environ.get('LUNDA_CLUB_ID')
    if not salt or not club_id:
        raise RuntimeError('LUNDA_SALT и LUNDA_CLUB_ID должны быть заданы в .env или окружении')
    return LundaSettings(salt=salt, club_id=club_id)


def telegram_settings() -> TelegramSettings:
    token = os.environ.get('TG_TOKEN')
    chat_id = os.environ.get('TG_CHAT_ID')
    if not token or not chat_id:
        raise RuntimeError('TG_TOKEN и TG_CHAT_ID должны быть заданы в .env или окружении')
    return TelegramSettings(token=token, owner_chat_id=int(chat_id))
