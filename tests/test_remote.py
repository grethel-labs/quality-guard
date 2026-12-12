"""``quality-guard check`` and ``full`` against a controller, as a pipeline calls them."""

import asyncio
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from quality_guard.remote import RemoteOptions, run_remote
from quality_guard.server.runs import Runs
from quality_guard.server.store import OPEN
from quality_guard.wire import Completion, FindingWire, RunResult
from server_helpers import Controller, controller

HEAD = "a" * 40


@pytest.fixture
async def qg(tmp_path: Path) -> AsyncIterator[Controller]:
    async with controller(tmp_path / "data") as made:
        made.platforms("forgejo", "", "acme/app").refs["main"] = "m" * 40
        await made.setup_repository("acme/app", gate="all-clean")
        yield made


async def pipeline_token(qg: Controller) -> str:
    answer = await qg.post(
        "/api/v1/admin/tokens",
        {"name": "ci", "repositories": ["acme/app"], "modes": ["check", "full"]},
    )
    return str(answer.json()["token"])


class Outcome:
    """Plays the runner: finishes the first open run with a result or an error."""

    def __init__(self, qg: Controller, completion: Completion) -> None:
        self.qg = qg
        self.completion = completion

    async def __call__(self) -> None:
        store = self.qg.app.state.controller.store
        runs: Runs = self.qg.app.state.runs
        runner = store.create_runner("r", "h")
        while True:
            claimed = store.claim(runner)
            if claimed is not None:
                await runs.complete(claimed.id, self.completion)
                return
            await asyncio.sleep(0.01)


def finished(findings: int = 0) -> Completion:
    found = [
        FindingWire(tool="ruff", rule="F401", path="a.py", line=n, message="m", fingerprint=f"f{n}")
        for n in range(findings)
    ]
    return Completion(ok=True, result=RunResult(sha=HEAD, findings=found, tools={"ruff": "1"}))


async def remote(
    qg: Controller, token: str, outcome: Completion | None = None, **more: Any
) -> tuple[int, str, str]:
    more.setdefault("mode", "check")
    options = RemoteOptions(
        server="https://qg.example", repo="acme/app", sha=HEAD, token=token, poll=0.01, **more
    )
    out, err = io.StringIO(), io.StringIO()
    transport = httpx.ASGITransport(app=qg.app)
    playing = asyncio.create_task(Outcome(qg, outcome)()) if outcome else None
    code = await run_remote(options, out=out, err=err, transport=transport)
    if playing:
        await playing
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize(
    ("outcome", "code", "word"),
    [
        (finished(), 0, "pass"),
        (finished(findings=2), 1, "fail"),
        (Completion(ok=False, error="the tools image is missing"), 2, "error"),
    ],
)
async def test_waiting_ends_with_the_runs_conclusion(
    qg: Controller, outcome: Completion, code: int, word: str
) -> None:
    secret = await pipeline_token(qg)
    got, out, err = await remote(qg, secret, outcome, wait=True)
    assert got == code, (out, err)
    assert word in out
    assert secret not in out + err


async def test_without_waiting_it_prints_the_id_and_succeeds(qg: Controller) -> None:
    secret = await pipeline_token(qg)
    code, out, _ = await remote(qg, secret)
    run = next(r for r in qg.app.state.controller.store.open_runs(1) if r.state in OPEN)
    assert (code, out.strip()) == (0, str(run.id))


async def test_without_a_token_it_is_an_error(qg: Controller) -> None:
    code, out, err = await remote(qg, "")
    assert code == 2
    assert "QUALITY_GUARD_TOKEN" in err
    assert out == ""


async def test_a_refused_token_is_an_error_that_does_not_show_the_token(qg: Controller) -> None:
    code, out, err = await remote(qg, "qgp_wrong-secret")
    assert code == 2
    assert "401" in err or "not valid" in err
    assert "wrong-secret" not in out + err


async def test_the_sarif_is_written_when_asked(qg: Controller, tmp_path: Path) -> None:
    secret = await pipeline_token(qg)
    target = tmp_path / "out.sarif"
    code, _, _ = await remote(qg, secret, finished(findings=1), wait=True, sarif=target)
    assert code == 1
    assert '"ruleId": "F401"' in target.read_text().replace('":"', '": "')


async def test_full_names_the_branch_with_base(qg: Controller) -> None:
    secret = await pipeline_token(qg)
    code, out, _ = await remote(qg, secret, mode="full", base="main")
    assert code == 0
    run = qg.app.state.controller.store.run(int(out))
    assert (run.mode, run.branch) == ("full", "main")


async def test_waiting_too_long_is_an_error(qg: Controller) -> None:
    secret = await pipeline_token(qg)
    code, _, err = await remote(qg, secret, wait=True, timeout=0.05)
    assert code == 2
    assert "did not finish" in err
