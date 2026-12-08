from pathlib import Path

import pytest

from quality_guard.rules.house import HouseRules, load_house

HOUSE_DIR = Path(__file__).parent / "fixtures" / "house"


@pytest.fixture
def house() -> HouseRules:
    return load_house(HOUSE_DIR)
