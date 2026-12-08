from pathlib import Path

import pytest

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.cache import ResultCache
from quality_guard.execute import ProcessResult
from quality_guard.rules.house import ConfigError, HouseRules
from quality_guard.scan import Mode, ScanError, scan


@pytest.fixture
def repo(git_repo: GitRepo) -> GitRepo:
    git_repo.write("a.py", "x = 1\n")
    git_repo.write("c.py", "y = 2\n")
    git_repo.write("notes.md", "# n\n")
    git_repo.commit()
    return git_repo


async def test_tools_run_in_parallel(house: HouseRules, repo: GitRepo) -> None:
    adapters = [FakeAdapter(name=name) for name in "abc"]
    result = await scan(
        repo.path,
        house,
        Mode.FULL,
        FakeExecutor(delay=0.2),
        adapters=adapters,
        trials={},
        parallel=4,
    )
    assert result.seconds < 0.5
    assert result.tools == {"a": "1.0", "b": "1.0", "c": "1.0"}
    assert len(result.findings) == 9
    assert all(f.fingerprint for f in result.findings)


@pytest.mark.parametrize(
    ("outcome", "problem"),
    [
        (ProcessResult(None, "", "", timed_out=True), "b: timed out"),
        (ProcessResult(127, "", "b: not found"), "b: could not be run: b: not found"),
        (ProcessResult(-9, "", ""), "b: could not be run: stopped by signal 9"),
        (ProcessResult(1, "x", "", truncated=True), "b: printed too much output"),
        (ProcessResult(1, "garbage\n", ""), "b: unreadable output: garbage"),
    ],
)
async def test_failure_is_an_error_not_clean(
    house: HouseRules, repo: GitRepo, outcome: ProcessResult, problem: str
) -> None:
    executor = FakeExecutor(outputs={"b": outcome})
    adapters = [FakeAdapter(name="a"), FakeAdapter(name="b")]
    with pytest.raises(ScanError) as error:
        await scan(repo.path, house, Mode.FULL, executor, adapters=adapters, trials={})
    assert error.value.problems == [problem]
    assert [call[0] for call in executor.calls].count("a") == 1


async def test_missing_tool_version_is_an_error(house: HouseRules, repo: GitRepo) -> None:
    executor = FakeExecutor(outputs={"a --version": ProcessResult(127, "", "no a")})
    with pytest.raises(ScanError, match="a: could not be run: no a"):
        await scan(repo.path, house, Mode.FULL, executor, adapters=[FakeAdapter()], trials={})


async def test_check_mode_files_scope_gets_only_existing_changed_files(
    house: HouseRules, repo: GitRepo
) -> None:
    repo.write("a.py", "x = 3\n")
    repo.write("b.py", "z = 1\n")
    repo.commit()
    repo.delete("b.py")
    repo.rename("c.py", "d.py")
    repo.commit()
    adapter = FakeAdapter()
    await scan(
        repo.path,
        house,
        Mode.CHECK,
        FakeExecutor(),
        changed={"a.py", "b.py", "d.py"},
        adapters=[adapter],
        trials={},
    )
    assert adapter.seen_files == [("a.py", "d.py")]


async def test_check_mode_needs_the_changed_files(house: HouseRules, repo: GitRepo) -> None:
    with pytest.raises(ValueError, match="changed"):
        await scan(repo.path, house, Mode.CHECK, FakeExecutor(), adapters=[], trials={})


async def test_part_scope_sees_everything_but_reports_only_changed(
    house: HouseRules, repo: GitRepo
) -> None:
    adapter = FakeAdapter(scope="part", languages=frozenset({"python"}))
    result = await scan(
        repo.path,
        house,
        Mode.CHECK,
        FakeExecutor(),
        changed={"a.py"},
        adapters=[adapter],
        trials={},
    )
    assert adapter.seen_files == [("a.py", "c.py")]
    assert [f.path for f in result.findings] == ["a.py"]


async def test_part_scope_is_skipped_when_nothing_it_reads_changed(
    house: HouseRules, repo: GitRepo
) -> None:
    adapter = FakeAdapter(scope="part", languages=frozenset({"python"}))
    await scan(
        repo.path,
        house,
        Mode.CHECK,
        FakeExecutor(),
        changed={"notes.md"},
        adapters=[adapter],
        trials={},
    )
    assert adapter.seen == []


async def test_one_unit_per_part_and_language(house: HouseRules, repo: GitRepo) -> None:
    repo.write(".quality-guard.yaml", "parts:\n- path: web\n  kind: web-app\n")
    repo.write("web/e.py", "x\n")
    repo.commit()
    files = FakeAdapter(name="f", languages=frozenset({"python", "markdown"}))
    whole = FakeAdapter(name="w", scope="repo")
    await scan(repo.path, house, Mode.FULL, FakeExecutor(), adapters=[files, whole], trials={})
    assert sorted((u.part_path, u.files) for u in files.seen) == [
        ("", ("a.py", "c.py")),
        ("", ("notes.md",)),
        ("web/", ("web/e.py",)),
    ]
    assert whole.seen_files == [(".quality-guard.yaml", "a.py", "c.py", "notes.md", "web/e.py")]
    assert next(u for u in files.seen if u.part_path == "web/").rules["house"]["kind"] == "web-app"


async def test_awkward_file_names_reach_the_tool_whole(house: HouseRules, repo: GitRepo) -> None:
    repo.write("-rf a b.py", "x\n")
    repo.commit()
    executor = FakeExecutor()
    result = await scan(repo.path, house, Mode.FULL, executor, adapters=[FakeAdapter()], trials={})
    assert "./-rf a b.py" in executor.calls[0]
    assert "-rf a b.py" in {f.path for f in result.findings}


async def test_trial_findings_and_failures_are_kept_apart(house: HouseRules, repo: GitRepo) -> None:
    executor = FakeExecutor(outputs={"u": ProcessResult(127, "", "no u")})
    adapters = [FakeAdapter(name="a"), FakeAdapter(name="t"), FakeAdapter(name="u")]
    result = await scan(
        repo.path, house, Mode.FULL, executor, adapters=adapters, trials={"t": "a", "u": "a"}
    )
    assert {f.tool for f in result.findings} == {"a"}
    assert {f.tool for f in result.trial_findings} == {"t"}
    assert result.notes == ("u: could not be run: no u",)


async def test_cache_skips_unchanged_files(
    house: HouseRules, repo: GitRepo, tmp_path: Path
) -> None:
    cache = ResultCache(tmp_path / "cache")
    first = await scan(
        repo.path,
        house,
        Mode.FULL,
        FakeExecutor(),
        cache=cache,
        adapters=[FakeAdapter()],
        trials={},
    )
    executor = FakeExecutor()
    second = await scan(
        repo.path, house, Mode.FULL, executor, cache=cache, adapters=[FakeAdapter()], trials={}
    )
    assert executor.calls == []
    assert second.findings == first.findings

    repo.write("a.py", "x = 4\n")
    repo.commit()
    executor = FakeExecutor()
    await scan(
        repo.path, house, Mode.FULL, executor, cache=cache, adapters=[FakeAdapter()], trials={}
    )
    assert executor.calls == [["a", "./a.py"]]


async def test_config_dir_is_outside_checkout_and_removed(house: HouseRules, repo: GitRepo) -> None:
    adapter = FakeAdapter()
    await scan(repo.path, house, Mode.FULL, FakeExecutor(), adapters=[adapter], trials={})
    [config] = adapter.config_dirs
    assert not config.is_relative_to(repo.path)
    assert not config.exists()


async def test_suppressions_overrides_and_suggestions_are_reported(
    house: HouseRules, repo: GitRepo
) -> None:
    repo.write("a.py", "import os  # noqa\n")
    repo.write(
        ".quality-guard.yaml",
        "override:\n- path: ruff.mccabe.max-complexity\n  value: 15\n  reason: parser\n",
    )
    repo.commit()
    result = await scan(repo.path, house, Mode.FULL, FakeExecutor(), adapters=[], trials={})
    assert [(f.rule, f.path) for f in result.findings] == [("house/suppression", "a.py")]
    assert [o.reason for o in result.overrides] == ["parser"]
    assert [(p.part.path, p.suggested) for p in result.suggested_parts] == [("", True)]


async def test_bad_repo_file_stops_the_scan(house: HouseRules, repo: GitRepo) -> None:
    repo.write(".quality-guard.yaml", "nope: 1\n")
    repo.commit()
    with pytest.raises(ConfigError):
        await scan(repo.path, house, Mode.FULL, FakeExecutor(), adapters=[], trials={})


def test_default_applies_needs_an_enabled_section(tmp_path: Path) -> None:
    class Tool(BaseAdapter):
        name = "t"

    def unit(rules: dict[str, object], files: tuple[str, ...] = ("a",)) -> RunUnit:
        return RunUnit(tmp_path, "", files, rules, tmp_path, tmp_path)

    assert Tool().applies(unit({"t": {}}))
    assert not Tool().applies(unit({}))
    assert not Tool().applies(unit({"t": {"enabled": False}}))
    assert not Tool().applies(unit({"t": {}}, files=()))
