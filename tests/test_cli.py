import json
from pathlib import Path

import jsonschema
import pytest

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard import __version__, cli
from quality_guard.execute import ProcessResult
from quality_guard.terminal import printable

SCHEMA = Path(__file__).parent / "fixtures" / "sarif-2.1.0.json"


@pytest.fixture
def house(tmp_path: Path) -> Path:
    folder = tmp_path / "rules"
    folder.mkdir()
    (folder / "house.yaml").write_text("house:\n  gate: all-clean\n")
    return folder


@pytest.fixture
def checkout(git_repo: GitRepo) -> GitRepo:
    git_repo.write("a.py", "x\n")
    git_repo.commit()
    return git_repo


def tools(monkeypatch: pytest.MonkeyPatch, executor: FakeExecutor) -> None:
    monkeypatch.setattr(cli, "ADAPTERS", (FakeAdapter(),))
    monkeypatch.setattr(cli, "TRIALS", {})
    monkeypatch.setattr(cli, "LocalExecutor", lambda: executor)


def silent() -> FakeExecutor:
    return FakeExecutor(outputs={"a": ProcessResult(0, "", "")})


def scan(checkout: GitRepo, house: Path, *more: str) -> int:
    return cli.main(["scan", str(checkout.path), "--house", str(house), *more])


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"quality-guard {__version__}"


def test_clean_scan_passes(
    checkout: GitRepo,
    house: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tools(monkeypatch, silent())
    assert scan(checkout, house) == 0
    assert "passed" in capsys.readouterr().out


def test_an_error_finding_fails_and_is_shown(
    checkout: GitRepo,
    house: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tools(monkeypatch, FakeExecutor())
    assert scan(checkout, house) == 1
    assert "a.py:1: a " in capsys.readouterr().out


def test_a_tool_that_breaks_is_exit_2_and_writes_no_report(
    checkout: GitRepo,
    house: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tools(monkeypatch, FakeExecutor(outputs={"a": ProcessResult(0, "garbage", "")}))
    report = tmp_path / "out.sarif"
    assert scan(checkout, house, "--sarif", str(report)) == 2
    assert not report.exists()
    assert "a: unreadable output" in capsys.readouterr().err


def test_a_bad_repository_file_is_named(
    checkout: GitRepo,
    house: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tools(monkeypatch, silent())
    checkout.write(".quality-guard.yaml", "override:\n- path: house.gate\n  value: all-clean\n")
    checkout.commit()
    assert scan(checkout, house) == 2
    error = capsys.readouterr().err
    assert ".quality-guard.yaml: override[0]" in error
    assert "reason" in error


def test_new_findings_needs_a_baseline_then_uses_it(
    checkout: GitRepo,
    house: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tools(monkeypatch, FakeExecutor())
    assert scan(checkout, house, "--gate", "new-findings") == 2
    assert "baseline required" in capsys.readouterr().err
    baseline = tmp_path / "base.sarif"
    assert scan(checkout, house, "--sarif", str(baseline)) == 1
    jsonschema.validate(json.loads(baseline.read_text()), json.loads(SCHEMA.read_text()))
    assert scan(checkout, house, "--gate", "new-findings", "--baseline", str(baseline)) == 0


def test_the_repository_can_override_the_gate(
    checkout: GitRepo, house: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools(monkeypatch, FakeExecutor())
    checkout.write(
        ".quality-guard.yaml",
        "override:\n- path: house.gate\n  value: new-findings\n  reason: old code\n",
    )
    checkout.commit()
    assert scan(checkout, house) == 2


def test_check_mode_scans_committed_and_uncommitted_changes(
    checkout: GitRepo,
    house: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tools(monkeypatch, FakeExecutor())
    base = checkout.git("rev-parse", "HEAD").strip()
    checkout.write("b.py", "x\n")
    checkout.commit()
    checkout.write("c.py", "x\n")  # not even added yet: not part of the checkout's files
    checkout.write("a.py", "y\n")
    assert scan(checkout, house, "--mode", "check", "--changed-from", base, "--json") == 1
    report = json.loads(capsys.readouterr().out)
    assert sorted(f["path"] for f in report["failing"]) == ["a.py", "b.py"]
    assert report["passed"] is False
    assert report["gate"] == "all-clean"


@pytest.mark.parametrize(
    "arguments",
    [["--mode", "check"], ["--mode", "check", "--changed-from", "--output=/tmp/x"]],
)
def test_check_mode_needs_a_real_reference(
    checkout: GitRepo, house: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    tools(monkeypatch, silent())
    with_equals = [a for a in arguments if not a.startswith("--output")]
    if len(with_equals) != len(arguments):
        with_equals[-1:] = ["--changed-from=--output=/tmp/x"]
    assert scan(checkout, house, *with_equals) == 2


def test_a_folder_that_is_no_checkout_is_exit_2(
    tmp_path: Path, house: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools(monkeypatch, silent())
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert cli.main(["scan", str(tmp_path), "--house", str(house)]) == 2


def test_control_characters_never_reach_the_terminal() -> None:
    assert printable("a\x1b[2Jb\nc") == "a?[2Jb?c"
