"""No adapter may take a failed tool for a clean one."""

from pathlib import Path

import pytest

from quality_guard.adapters.base import Adapter, RunUnit
from quality_guard.adapters.registry import ADAPTERS
from quality_guard.execute import ProcessResult


@pytest.mark.parametrize("adapter", ADAPTERS, ids=lambda a: a.name)
def test_a_failure_with_an_empty_report_is_an_error(adapter: Adapter, tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "jscpd-report.json").write_text('{"duplicates": []}')
    unit = RunUnit(tmp_path, "", ("a",), {}, config, tmp_path)
    accepted = []
    for code in (1, 2, 3, 101, 200, 205):
        for stdout in ("", "[]", "{}", '{"diagnostics": [], "comments": [], "findings": []}'):
            try:
                adapter.parse(ProcessResult(code, stdout, "thread panicked"), unit)
            except Exception:
                continue
            accepted.append((code, stdout))
    assert accepted == []
