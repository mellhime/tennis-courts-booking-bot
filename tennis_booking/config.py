"""Настройки из окружения и файла .env в корне проекта."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent / '.env'


@dataclass(frozen=True)
class ApiSettings:
    url: str
    key: str


@dataclass(frozen=True)
class TelegramSettings:
    token: str
    owner_chat_id: int  # пока бот отвечает только владельцу


def load_env_file(path: Path = ENV_FILE) -> None:
    """Добавляет переменные из .env в окружение; уже заданные в окружении не перезаписываются."""
    load_dotenv(path)


def api_settings() -> ApiSettings:
    url = os.environ.get('API_URL')
    key = os.environ.get('API_KEY')
    if not url or not key:
        raise RuntimeError('API_URL и API_KEY должны быть заданы в .env или окружении')
    return ApiSettings(url=url, key=key)


def telegram_settings() -> TelegramSettings:
    token = os.environ.get('TG_TOKEN')
    chat_id = os.environ.get('TG_CHAT_ID')
    if not token or not chat_id:
        raise RuntimeError('TG_TOKEN и TG_CHAT_ID должны быть заданы в .env или окружении')
    return TelegramSettings(token=token, owner_chat_id=int(chat_id))
