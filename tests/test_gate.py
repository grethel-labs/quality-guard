import json
from pathlib import Path

import pytest

from quality_guard.findings import Finding
from quality_guard.gate import BaselineError, GateSetting, decide_gate, load_baseline
from quality_guard.sarif import to_sarif

OLD = Finding("ruff", "F401", "a.py", 1, "m", fingerprint="old")
NEW = Finding("ruff", "F401", "b.py", 1, "m", fingerprint="new")
WARNING = Finding("rumdl", "MD013", "c.md", 1, "m", level="warning", fingerprint="w")
WHOLE = Finding("alint", "required-file", "", 0, "m", fingerprint="r")


def test_new_findings_ignores_baseline() -> None:
    result = decide_gate([OLD, NEW], GateSetting.NEW_FINDINGS, {"a.py", "b.py"}, {"old"})
    assert not result.passed
    assert result.failing == (NEW,)


def test_new_findings_fails_also_outside_the_changed_files() -> None:
    assert not decide_gate([NEW], GateSetting.NEW_FINDINGS, {"z.py"}, set()).passed


def test_touched_files_clean_fails_on_old_finding_in_touched_file() -> None:
    assert decide_gate([OLD], GateSetting.TOUCHED_FILES_CLEAN, {"a.py"}, None).failing == (OLD,)


def test_touched_files_clean_ignores_untouched() -> None:
    assert decide_gate([OLD], GateSetting.TOUCHED_FILES_CLEAN, {"z.py"}, None).passed


def test_touched_files_clean_keeps_findings_about_the_whole_repository() -> None:
    assert not decide_gate([WHOLE], GateSetting.TOUCHED_FILES_CLEAN, {"z.py"}, None).passed


def test_all_clean() -> None:
    assert not decide_gate([OLD], GateSetting.ALL_CLEAN, {"z.py"}, None).passed


def test_warnings_never_fail() -> None:
    assert decide_gate([WARNING], GateSetting.ALL_CLEAN, None, None).passed


def test_new_findings_needs_baseline() -> None:
    with pytest.raises(ValueError, match="baseline required"):
        decide_gate([OLD], GateSetting.NEW_FINDINGS, {"a.py"}, None)


def test_baseline_is_read_from_sarif(tmp_path: Path) -> None:
    path = tmp_path / "base.sarif"
    path.write_text(json.dumps(to_sarif([OLD, NEW], {"ruff": "1"})))
    assert load_baseline(path) == frozenset({"old", "new"})


@pytest.mark.parametrize("text", ["not json", "[]", "{}", '{"version": "2.1.0"}'])
def test_unreadable_baseline_is_an_error_not_empty(tmp_path: Path, text: str) -> None:
    path = tmp_path / "base.sarif"
    path.write_text(text)
    with pytest.raises(BaselineError):
        load_baseline(path)


def test_missing_baseline_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(BaselineError):
        load_baseline(tmp_path / "none.sarif")
