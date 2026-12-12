import json
from pathlib import Path

import pytest

from fakes import FakeExecutor
from git_repo import GitRepo
from quality_guard.commits import check_titles
from quality_guard.execute import ProcessResult
from quality_guard.rules.house import HouseRules, load_house
from quality_guard.scan import Mode, scan

RULES = {"house": {"commit-titles": {"types": ["feat", "fix"]}}}


def test_titles() -> None:
    bad = ["update stuff", "feature: x", "feat:x", "feat: "]
    found = check_titles(bad, RULES)
    assert [f.rule for f in found] == ["house/commit-title"] * 4
    assert all(f.tool == "house" and f.path == "" for f in found)
    assert "'update stuff'" in found[0].message
    good = ["feat: add x", "fix(api)!: y", "Merge branch 'main' into x", 'Revert "feat: x"']
    assert check_titles(good, RULES) == []
    assert check_titles(["whatever"], {}) == []


def _rules(tmp_path: Path, text: str) -> HouseRules:
    folder = tmp_path / "rules"
    folder.mkdir()
    (folder / "house.yaml").write_text(text)
    return load_house(folder)


async def test_a_changed_override_file_is_a_warning(tmp_path: Path, git_repo: GitRepo) -> None:
    house = _rules(tmp_path, "house:\n  gate: all-clean\n")
    git_repo.write("a.py", "x\n")
    git_repo.write(".quality-guard.yaml", "parts: []\n")
    git_repo.commit()
    result = await scan(
        git_repo.path,
        house,
        Mode.CHECK,
        FakeExecutor(),
        changed={".quality-guard.yaml"},
        adapters=(),
        trials={},
    )
    found = [f for f in result.findings if f.rule == "house/override-changed"]
    assert len(found) == 1
    assert found[0].level == "warning"
    assert found[0].path == ".quality-guard.yaml"


async def test_titles_are_checked_by_scan_and_a_repository_may_override_the_types(
    tmp_path: Path, git_repo: GitRepo
) -> None:
    house = _rules(tmp_path, "house:\n  commit-titles:\n    types: [feat]\n")
    git_repo.write("a.py", "x\n")
    git_repo.write(
        ".quality-guard.yaml",
        "override:\n  - path: house.commit-titles.types\n    value: [feat, wip]\n"
        "    reason: we keep work in progress apart\n",
    )
    git_repo.commit()
    result = await scan(
        git_repo.path,
        house,
        Mode.CHECK,
        FakeExecutor(),
        changed=set(),
        titles=["wip: x", "oops"],
        adapters=(),
        trials={},
    )
    assert [f.message for f in result.findings if f.rule == "house/commit-title"] == [
        "'oops' is not a conventional commit title: <type>[(scope)][!]: <text>,"
        " type one of feat, wip"
    ]


def test_the_cli_fails_on_a_bad_commit_subject(
    tmp_path: Path,
    git_repo: GitRepo,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from quality_guard import cli

    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "house.yaml").write_text(
        "house:\n  gate: all-clean\n  commit-titles:\n    types: [feat]\n"
    )
    monkeypatch.setattr(cli, "ADAPTERS", ())
    monkeypatch.setattr(cli, "TRIALS", {})
    monkeypatch.setattr(
        cli, "LocalExecutor", lambda: FakeExecutor(outputs={"a": ProcessResult(0, "", "")})
    )
    git_repo.write("a.py", "x\n")
    base = git_repo.commit()
    git_repo.write("b.py", "x\n")
    git_repo.git("add", "-A")
    git_repo.git("commit", "-q", "-m", "did things")
    arguments = ["scan", str(git_repo.path), "--house", str(rules), "--json"]
    assert cli.main([*arguments, "--mode", "check", "--changed-from", base]) == 1
    failing = json.loads(capsys.readouterr().out)["failing"]
    assert [f["rule"] for f in failing] == ["house/commit-title"]
