"""``quality-guard check`` and ``full``: start a run on a controller and, if asked, wait.

Exit 0: the run passed (or was only started), 1: findings fail the gate, 2: anything
else, so that a pipeline never mistakes a broken run for a clean one.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import httpx

from quality_guard import __version__
from quality_guard.terminal import printable

CREDENTIAL_VARIABLE = "QUALITY_GUARD_TOKEN"
_OPEN = ("queued", "waiting", "running")


class RemoteError(Exception):
    """The controller could not be asked, or its answer was not what was asked for."""


@dataclass(frozen=True)
class RemoteOptions:
    server: str
    repo: str
    sha: str
    mode: str  # "check" or "full"
    token: str
    base: str = ""  # check: the branch to compare with; full: the branch it scans
    wait: bool = False
    ai: bool = True
    sarif: Path | None = None
    ca: Path | None = None
    poll: float = 5.0
    timeout: float = 3600.0


def _client(
    options: RemoteOptions, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    verify: ssl.SSLContext | bool = True
    if options.ca is not None:
        verify = ssl.create_default_context(cadata=options.ca.read_text(encoding="ascii"))
    return httpx.AsyncClient(
        base_url=options.server.rstrip("/") + "/api/v1/",
        headers={
            "Authorization": f"Bearer {options.token}",
            "User-Agent": f"quality-guard/{__version__}",
        },
        verify=verify,
        transport=transport,
        timeout=httpx.Timeout(60.0, connect=10.0),
    )


async def _call(client: httpx.AsyncClient, method: str, path: str, **kwargs: Any) -> Any:
    try:
        response = await client.request(method, path, **kwargs)
    except httpx.HTTPError as error:
        raise RemoteError(f"the controller did not answer: {type(error).__name__}") from error
    if response.status_code >= httpx.codes.BAD_REQUEST:
        try:
            detail = response.json().get("detail", "")
        except ValueError:
            detail = ""
        raise RemoteError(f"the controller answered {response.status_code}: {detail}")
    return response.json()


def _body(options: RemoteOptions) -> dict[str, Any]:
    body: dict[str, Any] = {"repo": options.repo, "mode": options.mode, "sha": options.sha}
    body["ai"] = options.ai
    if options.base:
        body["base" if options.mode == "check" else "branch"] = options.base
    return body


async def _until_finished(
    client: httpx.AsyncClient, options: RemoteOptions, run_id: int
) -> dict[str, Any]:
    deadline = time.monotonic() + options.timeout
    while True:
        run: dict[str, Any] = await _call(client, "GET", f"runs/{run_id}")
        if run["state"] not in _OPEN:
            return run
        if time.monotonic() >= deadline:
            raise RemoteError(f"run {run_id} did not finish within {options.timeout:g} s")
        await asyncio.sleep(options.poll)


def _exit_code(run: dict[str, Any]) -> int:
    if run["state"] == "done":
        return {"pass": 0, "fail": 1}.get(run["conclusion"], 2)
    return 2


def _line(run: dict[str, Any]) -> str:
    conclusion = run["conclusion"] or run["state"]
    if run["state"] == "superseded":
        return f"run {run['id']}: superseded by a newer run of the same change"
    text = run["summary"] or run["error"] or ""
    return f"run {run['id']}: {conclusion}" + (f": {text}" if text else "")


async def run_remote(
    options: RemoteOptions,
    *,
    out: TextIO,
    err: TextIO,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """Starts the run; with ``wait``, follows it and answers with its conclusion."""

    def say(stream: TextIO, text: str) -> None:
        if options.token:
            text = text.replace(options.token, "***")
        stream.write(printable(text) + "\n")

    if not options.token:
        say(err, f"error: set {CREDENTIAL_VARIABLE} to a pipeline token")
        return 2
    try:
        async with _client(options, transport) as client:
            started = await _call(client, "POST", "runs", json=_body(options))
            run_id = int(started["id"])
            if not options.wait:
                say(out, str(run_id))
                return 0
            run = await _until_finished(client, options, run_id)
            say(out, _line(run))
            if options.sarif is not None and run["state"] == "done":
                document = await _call(client, "GET", f"runs/{run_id}/sarif")
                options.sarif.write_text(json.dumps(document, indent=1), encoding="utf-8")
            return _exit_code(run)
    except (RemoteError, OSError, ValueError, KeyError) as error:
        say(err, f"error: {error}")
        return 2
