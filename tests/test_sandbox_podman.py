"""The sandbox with the real Podman and the tools image: scripts/tools_image.sh build."""

import os
from pathlib import Path

import pytest

from quality_guard.runner.sandbox import Limits, Mount, Sandbox

pytestmark = pytest.mark.podman

IMAGE = os.environ.get("TOOLS_IMAGE", "localhost/quality-guard-tools:dev")
LIMITS = Limits(cgroups=os.environ.get("QG_CGROUPS", "1") != "0")


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    checkout, scratch = tmp_path / "checkout", tmp_path / "scratch"
    checkout.mkdir()
    scratch.mkdir(mode=0o700)
    (checkout / "a.py").write_text("x = 1\n")
    (scratch / "config.toml").write_text("line-length = 99\n")
    return checkout, scratch


def sandbox(checkout: Path, scratch: Path) -> Sandbox:
    return Sandbox(IMAGE, [Mount(checkout), Mount(scratch)], {}, LIMITS)


async def test_a_tool_reads_the_checkout_and_a_private_scratch_folder(
    folders: tuple[Path, Path],
) -> None:
    checkout, scratch = folders
    async with sandbox(checkout, scratch) as box:
        result = await box.run(["cat", "a.py", str(scratch / "config.toml")], checkout, 30)
    assert (result.exit_code, result.stdout) == (0, "x = 1\nline-length = 99\n")


async def test_a_tool_cannot_write_the_checkout_the_scratch_folder_or_the_image(
    folders: tuple[Path, Path],
) -> None:
    checkout, scratch = folders
    async with sandbox(checkout, scratch) as box:
        for target in (checkout / "new.py", scratch / "new", Path("/usr/local/new")):
            result = await box.run(["sh", "-c", f"echo x > {target}"], checkout, 30)
            assert result.exit_code != 0, target
        tmp = await box.run(["sh", "-c", "echo x > /tmp/f && cat /tmp/f"], checkout, 30)
        assert tmp.stdout == "x\n"
    assert not (checkout / "new.py").exists()
    assert not (scratch / "new").exists()


async def test_a_tool_cannot_reach_the_network(folders: tuple[Path, Path]) -> None:
    checkout, scratch = folders
    code = "import socket; socket.create_connection(('1.1.1.1', 443), 3)"
    async with sandbox(checkout, scratch) as box:
        result = await box.run(["python3", "-c", code], checkout, 30)
    assert result.exit_code != 0
    assert "Network is unreachable" in result.stderr


async def test_a_command_that_runs_too_long_is_stopped(folders: tuple[Path, Path]) -> None:
    checkout, scratch = folders
    async with sandbox(checkout, scratch) as box:
        result = await box.run(["sleep", "60"], checkout, 1)
    assert result.timed_out


async def test_the_runners_environment_stays_outside(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_SECRET", "s3cret-value")
    checkout, scratch = folders
    async with sandbox(checkout, scratch) as box:
        result = await box.run(["env"], checkout, 30)
    assert "s3cret-value" not in result.stdout
    assert "HOME=/home/sandbox" in result.stdout
