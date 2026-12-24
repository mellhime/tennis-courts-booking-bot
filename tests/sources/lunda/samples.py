"""Сохранённые ответы API Lunda из tests/fixtures/lunda/."""

import json
from pathlib import Path
from typing import Any

from tennis_booking.config import LundaSettings
from tennis_booking.models import Club
from tennis_booking.sources.lunda.api import CLUB_TITLE

SETTINGS = LundaSettings(salt='test-salt', club_id='00000000-0000-4000-8000-000000000001')  # клуб — как в фикстурах
CLUB = Club(id=SETTINGS.club_id, title=CLUB_TITLE)
FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'lunda'


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))
