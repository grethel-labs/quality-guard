"""Tool processes in a Podman container: no network, no capabilities, read-only, limits.

A runner starts one container per scan and runs every tool in it with ``podman exec``.
Folders are mounted at the same path as on the runner, so the scan's paths hold inside.
Shape from repo-guard 568ca0f (runner/sandbox.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from quality_guard.execute import MAX_OUTPUT, Capture, ProcessResult

# Podman prints its own warnings to the stream that carries a command's output.
_QUIET = ("--log-level=error",)
_KILL_AFTER = 5
_PODMAN_FAILED = 125  # podman exec's own error, not the command's
_TIMED_OUT = 124  # what timeout(1) answers
HOME = "/home/sandbox"  # a tmpfs: tools may keep caches there for one scan
RELAY = "/opt/tools/bin/relay"  # in the tools image; built from sandbox/relay.c
RELAY_PORT = 3128
# The tools image's own environment (container/tools/Containerfile). A root folder has
# no image configuration, so a sandbox started from one sets it itself.
BASE_PATH = "/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
TOOLS_ENV = {
    "PATH": "/opt/tools/bin:/opt/tools/python/bin:/opt/tools/node/node_modules/.bin:"
    f"/usr/local/cargo/bin:{BASE_PATH}",
    "RUSTUP_HOME": "/usr/local/rustup",
    "CARGO_HOME": "/usr/local/cargo",
    "LANG": "C.UTF-8",
}


def proxy_environment() -> dict[str, str]:
    """Tells the package managers where the relay listens."""
    proxy = f"http://127.0.0.1:{RELAY_PORT}"
    names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    return {**dict.fromkeys(names, proxy), "NO_PROXY": "", "no_proxy": ""}


class SandboxError(Exception):
    """The sandbox itself failed. This is never the fault of the repository."""


@dataclass(frozen=True)
class Mount:
    source: Path
    writable: bool = False
    target: Path | None = None  # None: the same path as on the runner

    def __post_init__(self) -> None:
        for path in (self.source, self.target or self.source):
            if not path.is_absolute():
                raise ValueError(f"a mount needs an absolute path: {path}")

    def volume(self) -> str:
        return (
            f"--volume={self.source}:{self.target or self.source}:{'rw' if self.writable else 'ro'}"
        )


@dataclass(frozen=True)
class Limits:
    memory_mb: int = 4096  # 0 leaves the limit out
    cpus: float = 2.0
    pids: int = 2048
    cgroups: bool = True  # False for hosts without cgroup delegation: then no limits
    # The runner runs in an unprivileged container itself: it has no subordinate IDs, so
    # root in the sandbox is the runner's own user, and the sandbox may not set a host
    # name. The outer container's limits apply instead of cgroups.
    nested: bool = False


class Sandbox:
    """An ``Executor`` whose commands run in one container. Use it with ``async with``."""

    def __init__(
        self,
        image: str | Path,
        mounts: Sequence[Mount],
        env: Mapping[str, str],
        limits: Limits,
        *,
        podman: str = "podman",
        max_output: int = MAX_OUTPUT,
        relay: Path | None = None,
    ) -> None:
        """``relay`` is the proxy's Unix socket: then the container's first process
        passes connections to it, and it is the only way out. Without it there is none.

        ``image`` names the tools image, or, as a path, a folder that holds the tools
        image's files: a runner in a container starts the sandbox from that."""
        self._image = image
        self._mounts = tuple(mounts)
        self._relay = relay
        if relay is not None:
            self._mounts += (Mount(relay.parent),)
        proxy = proxy_environment() if relay is not None else {}
        own = TOOLS_ENV if isinstance(image, Path) else {}
        self._env = {**own, "HOME": HOME, "CARGO_TARGET_DIR": f"{HOME}/target", **proxy, **env}
        self._limits = limits
        self._podman = podman
        self._max_output = max_output
        self._name = ""

    async def __aenter__(self) -> Sandbox:
        name = f"qg-{secrets.token_hex(8)}"
        arguments = [
            self._podman,
            *_QUIET,
            "run",
            "--detach",
            "--rm",
            f"--name={name}",
            "--network=none",
            "--pid=private",
            "--ipc=private",
            "--cap-drop=all",
            "--security-opt=no-new-privileges",
            "--security-opt=label=disable",
            *self._user_flags(),
            "--read-only",
            "--tmpfs=/tmp",
            f"--tmpfs={HOME}",
            *self._limit_flags(),
            *(m.volume() for m in self._mounts),
            *(f"--env={key}={value}" for key, value in self._env.items()),
            "--entrypoint=",
            *self._image_flags(),
            *self._first_process(),
        ]
        code, output = await _call(arguments, 900)
        if code != 0:
            raise SandboxError(f"the sandbox did not start: {_last_line(output)}")
        self._name = name
        return self

    def _user_flags(self) -> list[str]:
        if self._limits.nested:
            return ["--user=0:0", "--uts=host"]
        # The runner's own user: it can read the runner's private folders, no others.
        return ["--userns=keep-id", f"--user={os.getuid()}:{os.getgid()}"]

    def _image_flags(self) -> list[str]:
        if isinstance(self._image, Path):
            return ["--rootfs", str(self._image)]  # a switch: the path takes the image's place
        return ["--pull=missing", self._image]

    def _first_process(self) -> list[str]:
        if self._relay is None:
            return ["sleep", "infinity"]
        return [RELAY, str(self._relay), str(RELAY_PORT)]

    def _limit_flags(self) -> list[str]:
        if not self._limits.cgroups or self._limits.nested:
            return ["--cgroups=disabled"]
        flags = [f"--pids-limit={self._limits.pids}", f"--cpus={self._limits.cpus}"]
        if self._limits.memory_mb:
            flags.append(f"--memory={self._limits.memory_mb}m")
        return flags

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._name:
            name, self._name = self._name, ""
            await _call([self._podman, *_QUIET, "rm", "--force", "--time=0", name], 60)

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        """Runs one command in the container; ``timeout`` ends it from inside."""
        if not self._name:
            raise SandboxError("the sandbox is not running")
        seconds = max(1, math.ceil(timeout))
        arguments = [
            self._podman,
            *_QUIET,
            "exec",
            f"--workdir={cwd}",
            self._name,
            "timeout",
            "-k",
            str(_KILL_AFTER),
            str(seconds),
            *argv,
        ]
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert process.stdout is not None
        assert process.stderr is not None
        out, err = Capture(self._max_output), Capture(self._max_output)
        try:
            # The command ends itself; this only guards against a podman that hangs.
            async with asyncio.timeout(seconds + _KILL_AFTER + 30):
                await asyncio.gather(out.drain(process.stdout), err.drain(process.stderr))
                await process.wait()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            return ProcessResult(None, out.text(), err.text(), timed_out=True)
        code = process.returncode
        if code == _PODMAN_FAILED:
            raise SandboxError(f"podman exec failed: {_last_line(err.text())}")
        if code == _TIMED_OUT:
            return ProcessResult(None, out.text(), err.text(), timed_out=True)
        return ProcessResult(code, out.text(), err.text(), truncated=out.truncated or err.truncated)


async def _call(arguments: list[str], seconds: float) -> tuple[int, str]:
    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as error:
        raise SandboxError(f"{arguments[0]} could not be started: {error}") from error
    try:
        output, _ = await asyncio.wait_for(process.communicate(), seconds)
    except TimeoutError:
        process.kill()
        await process.wait()
        return 124, f"no answer within {seconds} seconds"
    return process.returncode or 0, output.decode(errors="replace")


def _last_line(output: str) -> str:
    lines = [line for line in output.strip().splitlines() if line.strip()]
    return lines[-1][:300] if lines else "no output"
