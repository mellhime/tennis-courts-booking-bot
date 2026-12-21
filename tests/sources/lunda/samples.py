"""Сохранённые ответы API Lunda из tests/fixtures/lunda/."""

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'lunda'


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))
