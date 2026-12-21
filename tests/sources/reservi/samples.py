"""Сохранённые ответы API из tests/fixtures/reservi/ и объекты, для которых они получены."""

import json
from pathlib import Path
from typing import Any

from tennis_booking.models import Club, Court, Service

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'reservi'

HARD = Club(id='53f148cf-9f36-11ea-bbca-0050568bac88', title='КРЫТЫЕ КОРТЫ ХАРД')
HARD_FROM_4 = Service(id='fab7c4cc-c223-11eb-bbe3-005056830fce', title='Крытый корт Хард  от 4 человек', price=3100)
HARD_UP_TO_4 = Service(id='6b9ec62e-c223-11eb-bbe3-005056830fce', title='Крытый корт Хард до 4 человек', price=2600)
HARD_COURT_1 = Court(club=HARD, id='54c38bd0-9f55-11ea-bbca-0050568bac88', title='Корт №1', service=HARD_FROM_4)


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))
