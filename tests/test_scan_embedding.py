"""A caller (the runner) gives the files, a scratch folder and a sandbox."""

import contextlib
import shutil
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard.execute import LocalExecutor, ProcessResult
from quality_guard.rules.house import HouseRules
from quality_guard.scan import Mode, scan


class Recorder(FakeExecutor):
    def __init__(self) -> None:
        super().__init__()
        self.folders: list[Path] = []

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        self.folders.append(cwd)
        return await super().run(argv, cwd, timeout)


async def test_a_folder_without_git_scans_the_given_files(
    house: HouseRules, git_repo: GitRepo
) -> None:
    git_repo.write("a.py", "x\n")
    git_repo.write("b.py", "x\n")
    git_repo.commit()
    shutil.rmtree(git_repo.path / ".git")
    adapter = FakeAdapter()
    result = await scan(
        git_repo.path,
        house,
        Mode.FULL,
        FakeExecutor(),
        adapters=[adapter],
        trials={},
        tracked=["a.py"],
    )
    assert [f.path for f in result.findings if f.tool == "a"] == ["a.py"]


async def test_links_and_names_outside_the_checkout_are_never_read(
    house: HouseRules, git_repo: GitRepo
) -> None:
    git_repo.write("a.py", "x\n")
    git_repo.symlink("host.py", "/etc/hostname")
    git_repo.commit()
    adapter = FakeAdapter()
    result = await scan(
        git_repo.path,
        house,
        Mode.FULL,
        FakeExecutor(),
        adapters=[adapter],
        trials={},
        tracked=["a.py", "host.py", "/etc/hostname", "../repo/a.py"],
    )
    assert adapter.seen_files == [("a.py",)]
    assert {f.path for f in result.findings} <= {"a.py", ""}


async def test_every_folder_a_tool_runs_in_is_below_scratch_or_the_checkout(
    house: HouseRules, git_repo: GitRepo, tmp_path: Path
) -> None:
    git_repo.write("a.py", "x\n")
    git_repo.commit()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    executor = Recorder()
    adapter = FakeAdapter()
    await scan(
        git_repo.path,
        house,
        Mode.FULL,
        executor,
        adapters=[adapter],
        trials={},
        scratch=scratch,
    )
    assert executor.folders
    for folder in executor.folders:
        assert folder.is_relative_to(scratch) or folder.is_relative_to(git_repo.path)
    assert all(d.is_relative_to(scratch) for d in adapter.config_dirs)


async def test_a_tool_that_runs_code_gets_its_own_sandbox_after_the_others(
    house: HouseRules, git_repo: GitRepo
) -> None:
    git_repo.write("a.py", "x\n")
    git_repo.commit()
    shared, own = Recorder(), Recorder()
    order: list[str] = []
    opened: list[str] = []

    @contextlib.asynccontextmanager
    async def isolated() -> AsyncIterator[Recorder]:
        opened.append("open")
        order.append("isolated")
        yield own

    plain = FakeAdapter(name="p")
    builder = FakeAdapter(name="b")
    builder.runs_code = True
    original = shared.run

    async def run(argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        order.append(argv[0])
        return await original(argv, cwd, timeout)

    shared.run = run  # type: ignore[method-assign]
    await scan(
        git_repo.path,
        house,
        Mode.FULL,
        shared,
        adapters=[builder, plain],
        trials={},
        isolated=isolated,
    )
    assert [c[0] for c in own.calls] == ["b"]
    assert [c[0] for c in shared.calls] == ["p"]
    assert opened == ["open"]
    assert order.index("isolated") > max(i for i, name in enumerate(order) if name == "p")


def test_the_local_executor_passes_on_only_the_named_variables() -> None:
    executor = LocalExecutor(passed_on=("PATH",))
    assert executor.passed_on == ("PATH",)


def test_clippy_runs_code() -> None:
    from quality_guard.adapters.clippy import Clippy

    assert Clippy().runs_code is True
    assert FakeAdapter().runs_code is False
