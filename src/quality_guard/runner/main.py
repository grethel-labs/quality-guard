"""The runner's loop: ask for a run, do it, hand in the result.

From repo-guard 568ca0f (runner/main.py); a run is one scan.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from quality_guard.runner.client import RefusedError, ServerClient, ServerError
from quality_guard.wire import Completion, Order, RunResult

log = logging.getLogger(__name__)

IDLE_SECONDS = 5.0
LOG_EVERY_SECONDS = 3.0
ALIVE_EVERY_SECONDS = 30.0
MAX_ERROR_CHARS = 2000

LogSink = Callable[[str], None]
Execute = Callable[[Order, Path, LogSink], Awaitable[RunResult]]


class _LogSender:
    """Collects a run's output and sends it in pieces; secrets are cut out first."""

    def __init__(self, client: ServerClient, run_id: int, secrets: Sequence[str]) -> None:
        self._client = client
        self._run_id = run_id
        self._secrets = [secret for secret in secrets if len(secret) >= 6]
        self._pending: list[str] = []
        self._silent = 0.0

    def add(self, text: str) -> None:
        self._pending.append(self.redact(text))

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

    async def flush(self, *, always: bool = False) -> None:
        text, self._pending = "".join(self._pending), []
        self._silent = 0.0 if text else self._silent + LOG_EVERY_SECONDS
        if not text and not always and self._silent < ALIVE_EVERY_SECONDS:
            return
        self._silent = 0.0
        with contextlib.suppress(ServerError):
            await self._client.log(self._run_id, text)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(LOG_EVERY_SECONDS)
            await self.flush()


def _clean(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


class Runner:
    def __init__(self, client: ServerClient, work: Path, execute: Execute) -> None:
        self._client = client
        self._work = work
        self._execute = execute

    async def run_forever(self) -> None:
        self._work.mkdir(parents=True, exist_ok=True)
        for leftover in self._work.glob("run-*"):
            await asyncio.to_thread(_clean, leftover)
        log.info("the runner is waiting for runs")
        while True:
            try:
                worked = await self.run_once()
            except ServerError as error:
                log.warning("%s", error)
                worked = False
            if not worked:
                await asyncio.sleep(IDLE_SECONDS)

    async def run_once(self) -> bool:
        """Takes one run if there is one. Returns whether it did."""
        order = await self._client.claim()
        if order is None:
            return False
        log.info("run %s: %s of %s", order.run_id, order.mode, order.repository.full_name)
        completion = await self._carry_out(order)
        log.info("run %s: %s", order.run_id, "done" if completion.ok else completion.error)
        try:
            await self._client.complete(order.run_id, completion)
        except RefusedError as error:
            if not completion.ok:
                raise
            # Too large, say: the run ends now with the reason, not after three retries.
            log.warning("run %s: %s", order.run_id, error)
            await self._client.complete(order.run_id, Completion(ok=False, error=str(error)))
        return True

    async def _carry_out(self, order: Order) -> Completion:
        # A new folder each time: one an earlier attempt left behind may not go away.
        self._work.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f"run-{order.run_id}-", dir=self._work))
        sender = _LogSender(
            self._client, order.run_id, [order.credential.token, order.rules.credential.token]
        )
        await sender.flush(always=True)  # the controller hears from the run at once
        sending = asyncio.create_task(sender.run())
        try:
            result = await self._execute(order, work, sender.add)
        except Exception as error:
            # Whatever went wrong in a run is the run's result; the runner goes on.
            log.exception("run %s failed", order.run_id)
            text = sender.redact(f"{type(error).__name__}: {error}")[:MAX_ERROR_CHARS]
            return Completion(ok=False, error=text)
        finally:
            sending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sending
            await sender.flush()
            await asyncio.to_thread(_clean, work)
        return Completion(ok=True, result=result)
