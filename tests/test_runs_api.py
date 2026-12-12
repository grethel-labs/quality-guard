import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from quality_guard.server.runs import Runs
from quality_guard.server.store import RunState
from quality_guard.wire import Completion, FindingWire, RunResult
from server_helpers import Controller, controller

SCHEMA = Path(__file__).parent / "fixtures" / "sarif-2.1.0.json"
HEAD = "a" * 40


@pytest.fixture
async def qg(tmp_path: Path) -> AsyncIterator[Controller]:
    async with controller(tmp_path / "data") as made:
        app = made.platforms("forgejo", "", "acme/app")
        app.refs |= {"main": "m" * 40, "v2.0": "2" * 40}
        await made.setup_repository("acme/app", gate="all-clean")
        await made.setup_repository("acme/other")
        yield made


async def token(qg: Controller, *modes: str, repositories: tuple[str, ...] = ("acme/app",)) -> str:
    answer = await qg.post(
        "/api/v1/admin/tokens",
        {
            "name": f"t{len(modes)}{len(repositories)}",
            "repositories": list(repositories),
            "modes": list(modes),
        },
    )
    return str(answer.json()["token"])


async def start(qg: Controller, secret: str, **body: Any) -> Any:
    return await qg.post("/api/v1/runs", {"repo": "acme/app", "mode": "check", **body}, secret)


async def test_a_check_is_started_shown_and_found_again(qg: Controller) -> None:
    secret = await token(qg, "check")
    made = await start(qg, secret, sha=HEAD)
    assert made.status_code == 201
    assert made.json()["state"] == "queued"
    again = await start(qg, secret, sha=HEAD)
    assert again.status_code == 200
    assert again.json()["id"] == made.json()["id"]
    shown = (await qg.http.get(f"/api/v1/runs/{made.json()['id']}", headers=qg.auth(secret))).json()
    assert shown["repo"] == "acme/app"
    assert (shown["mode"], shown["sha"], shown["base"]) == ("check", HEAD, "main")
    assert shown["findings"] == {"total": 0, "failing": 0}


async def test_a_ref_is_resolved_on_the_platform(qg: Controller) -> None:
    secret = await token(qg, "check")
    made = (await start(qg, secret, ref="v2.0")).json()
    assert made["sha"] == "2" * 40
    unknown = await start(qg, secret, ref="v9")
    assert unknown.status_code == 422


@pytest.mark.parametrize("body", [{}, {"sha": HEAD, "ref": "main"}, {"sha": "not-hex"}])
async def test_exactly_one_commit_is_named(qg: Controller, body: dict[str, str]) -> None:
    secret = await token(qg, "check")
    assert (await start(qg, secret, **body)).status_code == 422


async def test_a_token_sees_only_its_repositories(qg: Controller) -> None:
    mine = await token(qg, "check")
    theirs = await token(qg, "check", "full", repositories=("acme/other",))
    other = await qg.post(
        "/api/v1/runs", {"repo": "acme/other", "mode": "check", "sha": HEAD}, theirs
    )
    assert other.status_code == 201
    refused = await qg.post(
        "/api/v1/runs", {"repo": "acme/other", "mode": "check", "sha": HEAD}, mine
    )
    assert refused.status_code == 404
    for path in ("", "/sarif"):
        seen = await qg.http.get(f"/api/v1/runs/{other.json()['id']}{path}", headers=qg.auth(mine))
        assert seen.status_code == 404
    unknown = await qg.post("/api/v1/runs", {"repo": "no/such", "mode": "check", "sha": HEAD}, mine)
    assert unknown.status_code == 404


async def test_a_check_token_may_not_start_a_full_run(qg: Controller) -> None:
    secret = await token(qg, "check")
    answer = await start(qg, secret, mode="full", sha=HEAD)
    assert answer.status_code == 403


async def test_admin_and_runner_tokens_are_not_pipeline_tokens(qg: Controller) -> None:
    assert (await start(qg, qg.admin, sha=HEAD)).status_code == 401
    assert (await qg.http.post("/api/v1/runs", json={"repo": "acme/app"})).status_code == 401


async def test_a_full_run_names_its_branch(qg: Controller) -> None:
    secret = await token(qg, "full")
    made = (await start(qg, secret, mode="full", ref="main")).json()
    assert (made["mode"], made["branch"], made["base"]) == ("full", "main", "")


async def test_a_full_run_of_a_ref_that_is_not_the_default_branch_needs_its_branch(
    qg: Controller,
) -> None:
    secret = await token(qg, "full")
    qg.platforms("forgejo", "", "acme/app").refs["v1.2.0"] = "9" * 40
    refused = await start(qg, secret, mode="full", ref="v1.2.0")
    assert refused.status_code == 422
    assert "branch" in refused.json()["detail"]
    made = (await start(qg, secret, mode="full", ref="v1.2.0", branch="release")).json()
    assert (made["sha"], made["branch"]) == ("9" * 40, "release")
    by_sha = (await start(qg, secret, mode="full", sha="8" * 40)).json()
    assert by_sha["branch"] == "main"


async def test_sarif_is_there_once_the_run_is_done_and_it_validates(qg: Controller) -> None:
    secret = await token(qg, "check")
    made = (await start(qg, secret, sha=HEAD)).json()
    sarif = f"/api/v1/runs/{made['id']}/sarif"
    assert (await qg.http.get(sarif, headers=qg.auth(secret))).status_code == 409
    store = qg.app.state.controller.store
    runs: Runs = qg.app.state.runs
    runner = store.create_runner("r", "h")
    assert store.claim(runner) is not None
    found = FindingWire(
        tool="ruff", rule="F401", path="a.py", line=3, message="unused", fingerprint="f"
    )
    result = RunResult(sha=HEAD, findings=[found], tools={"ruff": "0.15.0"})
    await runs.complete(made["id"], Completion(ok=True, result=result))
    done = store.run(made["id"])
    assert done is not None
    assert done.state is RunState.DONE
    document = (await qg.http.get(sarif, headers=qg.auth(secret))).json()
    jsonschema.validate(document, json.loads(SCHEMA.read_text()))
    assert document["runs"][0]["results"][0]["ruleId"] == "F401"
    shown = (await qg.http.get(f"/api/v1/runs/{made['id']}", headers=qg.auth(secret))).json()
    assert (shown["state"], shown["conclusion"]) == ("done", "fail")
    assert shown["findings"] == {"total": 1, "failing": 1}
