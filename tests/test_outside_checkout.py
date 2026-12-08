"""Programs that read files from the folder they start in must start outside the checkout."""

from collections.abc import Sequence
from pathlib import Path

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard.adapters.base import RunUnit
from quality_guard.adapters.clippy import Clippy
from quality_guard.adapters.rustfmt import Rustfmt
from quality_guard.execute import ProcessResult
from quality_guard.rules.house import HouseRules
from quality_guard.scan import Mode, scan


class Recorder(FakeExecutor):
    def __init__(self) -> None:
        super().__init__()
        self.folders: list[tuple[str, Path]] = []

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        self.folders.append((" ".join(argv), cwd))
        return await super().run(argv, cwd, timeout)


async def test_versions_are_asked_outside_the_checkout(
    git_repo: GitRepo, house: HouseRules
) -> None:
    git_repo.write("a.py", "x\n")
    git_repo.commit()
    executor = Recorder()
    await scan(git_repo.path, house, Mode.FULL, executor, adapters=[FakeAdapter()], trials={})
    [version] = [cwd for argv, cwd in executor.folders if argv.endswith("--version")]
    assert not version.is_relative_to(git_repo.path.resolve())


def test_rust_tools_start_outside_the_checkout(tmp_path: Path) -> None:
    root, config = tmp_path / "repo", tmp_path / "config"
    root.mkdir()
    config.mkdir()
    unit = RunUnit(root, "", ("src/lib.rs",), {"clippy": {}, "rustfmt": {}}, config, root)
    assert Clippy().cwd(unit) == config
    assert str(root / "Cargo.toml") in Clippy().argv(unit)
    assert Rustfmt().cwd(unit) == config
    assert str(root / "src/lib.rs") in Rustfmt().argv(unit)
