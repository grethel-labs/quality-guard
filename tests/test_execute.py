import sys
from pathlib import Path

import pytest

from quality_guard.execute import LocalExecutor


async def test_output_and_exit_code(tmp_path: Path) -> None:
    result = await LocalExecutor().run(
        [sys.executable, "-c", "print('hi'); raise SystemExit(3)"], tmp_path, 20
    )
    assert (result.exit_code, result.stdout, result.timed_out) == (3, "hi\n", False)


async def test_timeout_stops_the_tool_and_its_children(tmp_path: Path) -> None:
    code = (
        "import subprocess, sys, time;"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']);"
        "time.sleep(30)"
    )
    result = await LocalExecutor().run([sys.executable, "-c", code], tmp_path, 0.5)
    assert result.timed_out
    assert result.exit_code is None


async def test_missing_program(tmp_path: Path) -> None:
    result = await LocalExecutor().run(["quality-guard-no-such-tool"], tmp_path, 5)
    assert result.exit_code == 127


async def test_output_is_capped(tmp_path: Path) -> None:
    result = await LocalExecutor(max_output=1000).run(
        [sys.executable, "-c", "print('x' * 100000)"], tmp_path, 20
    )
    assert result.truncated
    assert len(result.stdout) == 1000


async def test_secrets_of_the_caller_do_not_reach_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    result = await LocalExecutor().run(
        [sys.executable, "-c", "import os; print('GITHUB_TOKEN' in os.environ)"], tmp_path, 20
    )
    assert result.stdout == "False\n"
