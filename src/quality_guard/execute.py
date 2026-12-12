"""Running one tool. The sandbox of a later version has the same interface."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MAX_OUTPUT = 10 * 1024 * 1024
# What a tool may see of the caller's environment. Tokens and keys are not in it.
_PASSED_ON = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "CARGO_HOME", "RUSTUP_HOME")


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int | None  # None: it did not end by itself; negative: a signal
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False


class Executor(Protocol):
    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult: ...


class _Capture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.truncated = False

    async def drain(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(65536):
            room = self.limit - len(self.data)
            self.data += chunk[:room]
            self.truncated = self.truncated or len(chunk) > room

    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


class LocalExecutor:
    """Runs tools as local processes, without a shell. No isolation."""

    def __init__(self, max_output: int = MAX_OUTPUT, passed_on: Sequence[str] = _PASSED_ON) -> None:
        self.max_output = max_output
        self.passed_on = tuple(passed_on)

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        environment = {name: os.environ[name] for name in self.passed_on if name in os.environ}
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=environment,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as error:
            return ProcessResult(127, "", f"{argv[0]}: {error.strerror}")
        assert process.stdout is not None
        assert process.stderr is not None
        out, err = _Capture(self.max_output), _Capture(self.max_output)
        timed_out = False
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(out.drain(process.stdout), err.drain(process.stderr))
                await process.wait()
        except TimeoutError:
            timed_out = True
        finally:
            # Also ends whatever the tool started and left running.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
        return ProcessResult(
            None if timed_out else process.returncode,
            out.text(),
            err.text(),
            timed_out,
            out.truncated or err.truncated,
        )
