from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from quality_guard.server.store import RunState
from server_helpers import Controller, controller

HEAD = "a" * 40


@pytest.fixture
async def qg(tmp_path: Path) -> AsyncIterator[Controller]:
    async with controller(tmp_path / "data") as made:
        await made.setup_repository("acme/app", gate="all-clean")
        yield made


async def runner(qg: Controller, name: str) -> str:
    return str((await qg.post("/api/v1/admin/runners", {"name": name})).json()["token"])


async def claim(qg: Controller, token: str) -> httpx.Response:
    return await qg.http.post("/runner/v1/claim", json={"version": "t"}, headers=qg.auth(token))


async def test_a_runner_gets_an_order_with_both_credentials_and_only_once(
    qg: Controller,
) -> None:
    one, two = await runner(qg, "one"), await runner(qg, "two")
    assert (await claim(qg, one)).status_code == 204
    runs = qg.app.state.runs
    repository = qg.app.state.controller.store.repositories("acme/app")[0]
    run = await runs.request(repository, "check", HEAD, branch="topic")
    order = await claim(qg, one)
    assert order.status_code == 200
    body = order.json()
    assert (body["run_id"], body["sha"], body["base"], body["mode"]) == (
        run.id,
        HEAD,
        "main",
        "check",
    )
    assert body["credential"]["token"] == "platform-token"
    assert body["rules"]["sha"] == "1" * 40
    assert body["fetch_ref"] == "refs/heads/topic"
    assert (await claim(qg, two)).status_code == 204


async def test_only_the_runner_that_holds_a_run_may_log_and_complete_it(qg: Controller) -> None:
    one, two = await runner(qg, "one"), await runner(qg, "two")
    repository = qg.app.state.controller.store.repositories("acme/app")[0]
    run = await qg.app.state.runs.request(repository, "check", HEAD, branch="topic")
    await claim(qg, one)
    done = {"ok": True, "result": {"sha": HEAD, "gate": "all-clean"}}
    for token, expected in ((two, 409), (one, 204)):
        logged = await qg.http.post(
            f"/runner/v1/runs/{run.id}/log", json={"text": "x"}, headers=qg.auth(token)
        )
        assert logged.status_code == expected
        completed = await qg.http.post(
            f"/runner/v1/runs/{run.id}/complete", json=done, headers=qg.auth(token)
        )
        assert completed.status_code == expected
    finished = qg.app.state.controller.store.run(run.id)
    assert finished is not None
    assert finished.state is RunState.DONE
    assert qg.app.state.controller.store.log(run.id) == "x"
    again = await qg.http.post(
        f"/runner/v1/runs/{run.id}/complete", json=done, headers=qg.auth(one)
    )
    assert again.status_code == 409


async def test_a_pipeline_or_admin_token_is_no_runner(qg: Controller) -> None:
    assert (await claim(qg, qg.admin)).status_code == 401
    assert (await qg.http.post("/runner/v1/claim", json={})).status_code == 401


async def test_a_result_with_unknown_fields_is_refused(qg: Controller) -> None:
    one = await runner(qg, "one")
    repository = qg.app.state.controller.store.repositories("acme/app")[0]
    run = await qg.app.state.runs.request(repository, "check", HEAD, branch="topic")
    await claim(qg, one)
    bad = {"ok": True, "result": {"sha": HEAD, "verdict": "pass"}}
    answer = await qg.http.post(
        f"/runner/v1/runs/{run.id}/complete", json=bad, headers=qg.auth(one)
    )
    assert answer.status_code == 422


async def test_a_run_that_cannot_be_handed_out_ends_with_an_error_at_once(
    qg: Controller, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = await runner(qg, "one")
    runs = qg.app.state.runs
    repository = qg.app.state.controller.store.repositories("acme/app")[0]
    run = await runs.request(repository, "check", HEAD, branch="topic")

    async def broken(_run: object) -> None:
        raise LookupError("no connection 3")

    monkeypatch.setattr(runs, "order", broken)
    assert (await claim(qg, token)).status_code == 204
    ended = qg.app.state.controller.store.run(run.id)
    assert ended.state is RunState.ERROR
    assert "LookupError" in ended.error
