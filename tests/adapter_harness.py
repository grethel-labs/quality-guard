"""Run one adapter against its fixture with the real tool.

A fixture is ``tests/fixtures/adapters/<name>/``: a house, a small repository with a
configuration file of the tool that would change the outcome if it were read, and what
has to be found.
"""

import shutil
from pathlib import Path
from typing import Any

import yaml

from git_repo import GitRepo
from quality_guard.adapters.base import Adapter
from quality_guard.execute import LocalExecutor
from quality_guard.rules.house import load_house
from quality_guard.scan import Mode, ScanResult, scan

FIXTURES = Path(__file__).parent / "fixtures" / "adapters"

# Put together here, so that no file in Git holds anything that looks like a key.
PLACEHOLDERS = {
    "@@GITHUB_TOKEN@@": "ghp_" + "wWPw5k4aXcaT4fNP0UcnZwJUVFk6LO0pINUx",
}


def expectation(fixture: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((fixture / "expect.yaml").read_text())
    return data


async def run_adapter_fixture(adapter: Adapter, fixture: Path, work: Path) -> ScanResult:
    checkout = work / "repo"
    shutil.copytree(fixture / "repo", checkout)
    for path in checkout.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for placeholder, value in PLACEHOLDERS.items():
                data = data.replace(placeholder.encode(), value.encode())
            path.write_bytes(data)
    GitRepo(checkout).commit()
    return await scan(
        checkout,
        load_house(fixture / "house"),
        Mode.FULL,
        LocalExecutor(),
        adapters=[adapter],
        trials={},
    )
