from pathlib import Path

import pytest

from git_repo import GitRepo
from quality_guard.rules.house import HouseRules, load_house

HOUSE_DIR = Path(__file__).parent / "fixtures" / "house"


@pytest.fixture
def house() -> HouseRules:
    return load_house(HOUSE_DIR)


@pytest.fixture
def git_repo(tmp_path: Path) -> GitRepo:
    return GitRepo(tmp_path / "repo")
