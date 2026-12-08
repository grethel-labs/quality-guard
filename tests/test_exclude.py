import pytest

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard.adapters.base import Scope
from quality_guard.execute import ProcessResult
from quality_guard.rules.house import ConfigError, HouseRules, load_house
from quality_guard.scan import Mode, scan


def house_at(git_repo: GitRepo) -> HouseRules:
    folder = git_repo.path.parent / "house"
    folder.mkdir()
    (folder / "house.yaml").write_text("layout:\n  forbidden: ['**/*.key']\n")
    return load_house(folder)


def repository(git_repo: GitRepo) -> None:
    git_repo.write("app.py", "x\n")
    git_repo.write("data/broken.py", "# noqa\n")
    git_repo.write("data/deep/x.key", "k\n")
    git_repo.write(
        ".quality-guard.yaml", "exclude:\n- path: data/\n  reason: deliberately broken\n"
    )
    git_repo.commit()


async def test_excluded_files_are_neither_passed_to_tools_nor_reported(git_repo: GitRepo) -> None:
    repository(git_repo)
    adapter = FakeAdapter()
    result = await scan(
        git_repo.path,
        house_at(git_repo),
        Mode.FULL,
        FakeExecutor(),
        adapters=[adapter],
        trials={},
    )
    assert not any(name.startswith("data/") for files in adapter.seen_files for name in files)
    assert not any(f.path.startswith("data/") for f in result.findings)
    assert [(e.path, e.reason) for e in result.excluded] == [("data/", "deliberately broken")]


async def test_a_whole_part_tool_cannot_report_excluded_files(git_repo: GitRepo) -> None:
    repository(git_repo)
    scope: Scope = "part"
    result = await scan(
        git_repo.path,
        house_at(git_repo),
        Mode.CHECK,
        FakeExecutor(outputs={"a": ProcessResult(1, "data/broken.py:1:r\napp.py:1:r\n", "")}),
        changed={"app.py", "data/broken.py"},
        adapters=[FakeAdapter(scope=scope)],
        trials={},
    )
    assert {f.path for f in result.findings} == {"app.py"}


def test_an_exclusion_needs_a_reason(git_repo: GitRepo) -> None:
    git_repo.write(".quality-guard.yaml", "exclude:\n- path: data/\n")
    from quality_guard.rules.repofile import load_repo_file

    with pytest.raises(ConfigError, match=r"exclude\[0\]: reason"):
        load_repo_file(git_repo.path, house_at(git_repo))
