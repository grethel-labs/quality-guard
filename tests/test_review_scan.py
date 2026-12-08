"""Findings of the final review: places where something could silently disappear."""

from pathlib import Path

import pytest

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard.adapters.base import RunUnit, Scope
from quality_guard.adapters.registry import ADAPTERS
from quality_guard.cache import ResultCache
from quality_guard.rules.house import HouseRules, load_house
from quality_guard.sarif import to_sarif
from quality_guard.scan import Mode, ScanResult, scan
from quality_guard.suppressions import find_suppressions


def house_with(git_repo: GitRepo, text: str) -> HouseRules:
    folder = git_repo.path.parent / "rules"
    folder.mkdir()
    (folder / "house.yaml").write_text(text)
    return load_house(folder)


async def run(git_repo: GitRepo, house: HouseRules, adapter: FakeAdapter) -> ScanResult:
    return await scan(
        git_repo.path, house, Mode.FULL, FakeExecutor(), adapters=[adapter], trials={}
    )


def test_only_tools_that_read_one_file_at_a_time_are_cached() -> None:
    cached = {a.name for a in ADAPTERS if a.cacheable}
    assert not cached & {"clang-tidy", "actionlint", "rustfmt", "ruff", "oxlint", "shellcheck"}
    assert {"typos", "yamllint"} <= cached


async def test_a_tool_that_reads_other_files_is_run_again(
    git_repo: GitRepo, tmp_path: Path
) -> None:
    class Follows(FakeAdapter):
        cacheable = False

    git_repo.write("a.c", '#include "a.h"\n')
    git_repo.commit()
    house = house_with(git_repo, "{}\n")
    adapter = Follows()
    cache = ResultCache(tmp_path / "cache")
    for _ in range(2):
        await scan(
            git_repo.path,
            house,
            Mode.FULL,
            FakeExecutor(),
            cache=cache,
            adapters=[adapter],
            trials={},
        )
    assert len(adapter.seen) == 2


@pytest.mark.parametrize(
    ("language", "line"),
    [
        ("python", "# flake8: noqa"),
        ("python", "import os  # NOQA"),
        ("python", "# isort: skip_file"),
        ("python", "import a  # tach-ignore"),
        ("rust", "#![cfg_attr(all(), allow(clippy::all))]"),
        ("rust", "#[cfg_attr(not(test), expect(unused))]"),
        ("markdown", '<!-- markdownlint-configure-file {"MD001": false} -->'),
        ("markdown", "<!-- rumdl-configure-file {} -->"),
    ],
)
def test_suppressions_the_tools_honour_are_reported(language: str, line: str) -> None:
    assert find_suppressions("f", f"{line}\n", language, ())


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("latin.py", b"# caf\xe9\nx = 1\n"),
        ("evil.js", b"// \x00\neval(input)\n"),
        ("n\udce4me.py", b"x = 1\n"),
    ],
)
async def test_a_source_file_that_cannot_be_read_is_a_finding_not_a_gap(
    git_repo: GitRepo, name: str, content: bytes
) -> None:
    git_repo.write_bytes(name, content)
    git_repo.write("ok.py", "x\n")
    git_repo.commit()
    adapter = FakeAdapter()
    result = await run(git_repo, house_with(git_repo, "{}\n"), adapter)
    assert adapter.seen_files == [("ok.py",)]
    [finding] = [f for f in result.findings if f.tool == "house"]
    assert (finding.rule, finding.level) == ("house/unreadable", "error")
    to_sarif(result.findings, result.tools)  # the path can be written


async def test_pictures_are_not_unreadable_source(git_repo: GitRepo) -> None:
    git_repo.write_bytes("logo.png", b"\x89PNG\x00\x00")
    git_repo.commit()
    result = await run(git_repo, house_with(git_repo, "{}\n"), FakeAdapter())
    assert result.findings == ()


async def test_layout_sees_binary_files_links_and_brace_patterns(git_repo: GitRepo) -> None:
    git_repo.write_bytes(".DS_Store", b"\x00\x01")
    git_repo.symlink("secret.key", "/etc/hostname")
    git_repo.write("src/Bad_Name.ts", "x\n")
    git_repo.commit()
    house = house_with(
        git_repo,
        "layout:\n  forbidden: ['**/.DS_Store', '**/*.key']\n"
        "  names:\n    - files: '**/*.{ts,css}'\n      style: kebab\n",
    )
    result = await run(git_repo, house, FakeAdapter())
    assert sorted((f.rule, f.path) for f in result.findings if f.tool == "layout") == [
        ("layout/forbidden", ".DS_Store"),
        ("layout/forbidden", "secret.key"),
        ("layout/name", "src/Bad_Name.ts"),
    ]


async def test_a_linter_that_cannot_run_fails_the_scan_result(git_repo: GitRepo) -> None:
    class Needs(FakeAdapter):
        required = True

        def skip_reason(self, unit: RunUnit) -> str | None:
            return "no lock file"

    git_repo.write("a.rs", "x\n")
    git_repo.commit()
    scope: Scope = "part"
    result = await run(git_repo, house_with(git_repo, "{}\n"), Needs(scope=scope))
    [finding] = result.findings
    assert (finding.rule, finding.level, finding.message) == ("a/not-run", "error", "no lock file")


def test_clippy_has_to_run() -> None:
    assert next(a for a in ADAPTERS if a.name == "clippy").required
