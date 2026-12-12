"""Run one adapter against its fixture with the real tool.

A fixture is ``tests/fixtures/adapters/<name>/``: a house, a small repository with a
configuration file of the tool that would change the outcome if it were read, and what
has to be found.
"""

import contextlib
import shutil
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import yaml

from git_repo import GitRepo
from quality_guard.adapters.base import Adapter
from quality_guard.execute import Executor, LocalExecutor
from quality_guard.rules.house import load_house
from quality_guard.runner.sandbox import Mount
from quality_guard.scan import Mode, ScanResult, scan, scratch_folders

FIXTURES = Path(__file__).parent / "fixtures" / "adapters"

# Put together here, so that no file in Git holds anything that looks like a key.
PLACEHOLDERS = {
    "@@GITHUB_TOKEN@@": "ghp_" + "wWPw5k4aXcaT4fNP0UcnZwJUVFk6LO0pINUx",
}


def expectation(fixture: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((fixture / "expect.yaml").read_text())
    return data


Executors = Callable[[Sequence[Mount]], AbstractAsyncContextManager[Executor]]


@contextlib.asynccontextmanager
async def local(_mounts: Sequence[Mount]) -> AsyncIterator[Executor]:
    yield LocalExecutor()


def copy_fixture(fixture: Path, checkout: Path) -> None:
    shutil.copytree(fixture / "repo", checkout)
    for path in checkout.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for placeholder, value in PLACEHOLDERS.items():
                data = data.replace(placeholder.encode(), value.encode())
            path.write_bytes(data)
    GitRepo(checkout).commit()


async def run_adapter_fixture(
    adapter: Adapter, fixture: Path, work: Path, executors: Executors = local
) -> ScanResult:
    """Scans the fixture with one adapter; ``executors`` gets the folders a tool may use."""
    checkout, scratch = work / "repo", work / "scratch"
    copy_fixture(fixture, checkout)
    config, output = scratch_folders(scratch)
    folders = [
        Mount(checkout),
        Mount((fixture / "house").resolve()),
        Mount(config),
        Mount(output, writable=True),
    ]
    async with executors(folders) as executor:
        return await scan(
            checkout,
            load_house(fixture / "house"),
            Mode.FULL,
            executor,
            adapters=[adapter],
            trials={},
            scratch=scratch,
            isolated=lambda: executors(folders),
        )
