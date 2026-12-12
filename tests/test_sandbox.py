"""The sandbox's use of Podman, with a stand-in for Podman that records its arguments."""

import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest

from quality_guard.runner.sandbox import (
    BASE_PATH,
    TOOLS_ENV,
    Limits,
    Mount,
    Sandbox,
    SandboxError,
)

ROOT = Path(__file__).resolve().parent.parent

FAKE = """#!{python}
import json, os, sys
with open({log!r}, "a") as out:
    out.write(json.dumps(sys.argv[1:]) + "\\n")
command = sys.argv[2] if sys.argv[1].startswith("--log-level") else sys.argv[1]
if command == "run":
    if os.environ.get("FAKE_RUN_FAILS"):
        print("Error: no such image", file=sys.stderr)
        sys.exit(125)
    print("abc123")
elif command == "exec":
    print("out")
    print("err", file=sys.stderr)
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


@pytest.fixture
def podman(tmp_path: Path) -> tuple[str, Path]:
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "podman"
    script.write_text(FAKE.format(python=sys.executable, log=str(log)))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script), log


def calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()]


def command(call: list[str]) -> str:
    return next(part for part in call if not part.startswith("--log-level"))


async def test_the_container_is_shut_off_and_holds_only_what_it_is_given(
    podman: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNNER_SECRET", "s3cret-value")
    binary, log = podman
    checkout, scratch = tmp_path / "checkout", tmp_path / "scratch"
    sandbox = Sandbox(
        "tools@sha256:1",
        [Mount(checkout), Mount(scratch, writable=True)],
        {"VIRTUAL_ENV": "/deps/venv"},
        Limits(memory_mb=1024, cpus=1.5, pids=300),
        podman=binary,
    )
    async with sandbox:
        result = await sandbox.run(["ruff", "check", "."], checkout, 30)
    assert (result.exit_code, result.stdout, result.stderr) == (0, "out\n", "err\n")
    run, execute, remove = calls(log)
    assert command(run) == "run"
    for flag in (
        "--network=none",
        "--pid=private",
        "--ipc=private",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--userns=keep-id",
        f"--user={os.getuid()}:{os.getgid()}",
        "--read-only",
        "--tmpfs=/tmp",
        "--pids-limit=300",
        "--cpus=1.5",
        "--memory=1024m",
        f"--volume={checkout}:{checkout}:ro",
        f"--volume={scratch}:{scratch}:rw",
        "--tmpfs=/home/sandbox",
        "--env=HOME=/home/sandbox",
        "--env=CARGO_TARGET_DIR=/home/sandbox/target",
        "--env=VIRTUAL_ENV=/deps/venv",
    ):
        assert flag in run, flag
    assert run[-3:] == ["tools@sha256:1", "sleep", "infinity"]
    assert "s3cret-value" not in json.dumps(calls(log))
    assert not any(part.startswith("--env-host") for part in run)
    assert command(execute) == "exec"
    assert execute[execute.index("exec") + 1 :] == [
        f"--workdir={checkout}",
        _name(run),
        "timeout",
        "-k",
        "5",
        "30",
        "ruff",
        "check",
        ".",
    ]
    assert command(remove) == "rm"
    assert "--force" in remove


def _name(run: list[str]) -> str:
    return next(part.split("=", 1)[1] for part in run if part.startswith("--name="))


async def test_without_cgroups_there_are_no_limits(
    podman: tuple[str, Path], tmp_path: Path
) -> None:
    binary, log = podman
    async with Sandbox("i", [], {}, Limits(cgroups=False), podman=binary):
        pass
    run = calls(log)[0]
    assert "--cgroups=disabled" in run
    assert not any(part.startswith(("--memory", "--cpus", "--pids-limit")) for part in run)


async def test_a_runner_in_a_container_runs_the_tools_from_a_root_folder(
    podman: tuple[str, Path], tmp_path: Path
) -> None:
    binary, log = podman
    root = tmp_path / "tools-root"
    async with Sandbox(root, [], {"VIRTUAL_ENV": "/v"}, Limits(nested=True), podman=binary):
        pass
    run = calls(log)[0]
    assert run[-4:] == ["--rootfs", str(root), "sleep", "infinity"]
    assert not any(part.startswith("--pull") for part in run)
    for flag in (
        "--user=0:0",
        "--uts=host",
        "--pid=private",
        "--ipc=private",
        "--cgroups=disabled",
        "--network=none",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--read-only",
        f"--env=PATH={TOOLS_ENV['PATH']}",
        "--env=VIRTUAL_ENV=/v",
    ):
        assert flag in run, flag
    assert "--userns=keep-id" not in run
    assert not any(part.startswith(("--memory", "--cpus", "--pids-limit")) for part in run)


def test_the_tools_environment_is_the_one_of_the_tools_image() -> None:
    containerfile = (ROOT / "container" / "tools" / "Containerfile").read_text()
    block = containerfile[containerfile.rindex("ENV PATH=") + len("ENV ") :]
    pairs = re.findall(r"([A-Z_]+)=(\S+)", block.split("\nRUN", 1)[0])
    declared = {name: value.replace("$PATH", BASE_PATH) for name, value in pairs}
    assert declared == TOOLS_ENV


async def test_a_command_that_times_out_says_so(
    podman: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "124")
    async with Sandbox("i", [], {}, Limits(), podman=podman[0]) as sandbox:
        result = await sandbox.run(["sleep", "60"], tmp_path, 1)
    assert result.timed_out
    assert result.exit_code is None


async def test_a_sandbox_that_does_not_start_raises_and_leaves_nothing(
    podman: tuple[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_RUN_FAILS", "1")
    binary, log = podman
    with pytest.raises(SandboxError, match="no such image"):
        async with Sandbox("i", [], {}, Limits(), podman=binary):
            pytest.fail("the body must not run")
    assert [command(c) for c in calls(log)] == ["run"]


async def test_the_container_is_removed_when_the_body_fails(podman: tuple[str, Path]) -> None:
    binary, log = podman
    with pytest.raises(RuntimeError):
        async with Sandbox("i", [], {}, Limits(), podman=binary):
            raise RuntimeError("boom")
    assert [command(c) for c in calls(log)] == ["run", "rm"]


async def test_a_podman_error_in_exec_is_a_sandbox_error(
    podman: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "125")
    async with Sandbox("i", [], {}, Limits(), podman=podman[0]) as sandbox:
        with pytest.raises(SandboxError):
            await sandbox.run(["true"], tmp_path, 5)


def test_a_mount_must_be_an_absolute_path() -> None:
    with pytest.raises(ValueError, match="absolute"):
        Mount(Path("relative"))


async def test_with_a_relay_the_only_way_out_is_the_proxy_socket(
    podman: tuple[str, Path], tmp_path: Path
) -> None:
    binary, log = podman
    socket = tmp_path / "proxy" / "proxy.sock"
    async with Sandbox("i", [], {}, Limits(), podman=binary, relay=socket):
        pass
    run = calls(log)[0]
    assert "--network=none" in run
    assert f"--volume={socket.parent}:{socket.parent}:ro" in run
    assert run[-4:] == ["i", "/opt/tools/bin/relay", str(socket), "3128"]
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert f"--env={name}=http://127.0.0.1:3128" in run


async def test_a_folder_can_be_mounted_at_another_place(
    podman: tuple[str, Path], tmp_path: Path
) -> None:
    binary, log = podman
    modules, checkout = tmp_path / "cache" / "node_modules", tmp_path / "checkout"
    mount = Mount(modules, target=checkout / "web" / "node_modules")
    async with Sandbox("i", [Mount(checkout), mount], {}, Limits(), podman=binary):
        pass
    assert f"--volume={modules}:{checkout}/web/node_modules:ro" in calls(log)[0]


def test_a_mount_target_must_be_absolute() -> None:
    with pytest.raises(ValueError, match="absolute"):
        Mount(Path("/a"), target=Path("b"))
