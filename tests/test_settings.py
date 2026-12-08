from pathlib import Path

from quality_guard.adapters.base import RunUnit
from quality_guard.adapters.common import settings


def test_keys_of_quality_guard_never_reach_a_tool() -> None:
    section = {"enabled": True, "level": "warning", "warn-rules": ["x"], "select": ["E"]}
    unit = RunUnit(Path(), "", (), {"ruff": section}, Path(), Path())
    assert settings(unit, "ruff") == {"select": ["E"]}
