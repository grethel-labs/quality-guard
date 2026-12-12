import stat
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from server_helpers import Controller, controller


@pytest.fixture
async def qg(tmp_path: Path) -> AsyncIterator[Controller]:
    async with controller(tmp_path / "data") as made:
        yield made


async def test_the_first_start_writes_a_private_admin_token(qg: Controller) -> None:
    path = qg.data / "admin-token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert qg.admin.startswith("qga_")


async def test_a_second_start_keeps_the_admin_token(tmp_path: Path) -> None:
    async with controller(tmp_path / "d") as first:
        token = first.admin
    async with controller(tmp_path / "d") as second:
        assert second.admin == token
        listed = await second.http.get("/api/v1/admin/runners", headers=second.auth(token))
        assert listed.status_code == 200


async def test_no_token_is_401_and_a_wrong_one_too(qg: Controller) -> None:
    assert (await qg.http.get("/api/v1/admin/runners")).status_code == 401
    wrong = await qg.http.get("/api/v1/admin/runners", headers=qg.auth("qga_nope"))
    assert wrong.status_code == 401


async def test_a_runner_token_on_an_admin_route_is_403(qg: Controller) -> None:
    made = await qg.post("/api/v1/admin/runners", {"name": "r1"})
    assert made.status_code == 201
    runner_token = made.json()["token"]
    assert runner_token.startswith("qgr_")
    answer = await qg.http.get("/api/v1/admin/runners", headers=qg.auth(runner_token))
    assert answer.status_code == 403
    listed = await qg.http.get("/api/v1/admin/runners", headers=qg.auth(qg.admin))
    assert [r["name"] for r in listed.json()] == ["r1"]
    assert "token" not in listed.json()[0]


async def test_secrets_never_appear_in_a_response_after_their_creation(qg: Controller) -> None:
    repository = await qg.setup_repository()
    hook = repository["webhook_secret"]
    assert repository["webhook_url"] == f"https://qg.example/api/v1/webhooks/{repository['id']}"
    token = (
        await qg.post(
            "/api/v1/admin/tokens",
            {"name": "ci", "repositories": ["acme/app"], "modes": ["check"]},
        )
    ).json()["token"]
    assert token.startswith("qgp_")
    seen = ""
    for kind in ("connections", "repositories", "runners", "tokens", "rules"):
        seen += (await qg.http.get(f"/api/v1/admin/{kind}", headers=qg.auth(qg.admin))).text
    assert "platform-token" not in seen
    assert hook not in seen
    assert token not in seen
    assert qg.admin not in seen


async def test_a_new_repository_takes_its_default_branch_from_the_platform(
    qg: Controller,
) -> None:
    qg.platforms("forgejo", "", "acme/app").default_branch = "trunk"
    repository = await qg.setup_repository()
    assert repository["default_branch"] == "trunk"
    assert repository["watched"] == ["trunk"]
    assert repository["gate"] == ""
    changed = await qg.http.patch(
        f"/api/v1/admin/repositories/{repository['id']}",
        json={"watched": ["trunk", "release"], "gate": "all-clean"},
        headers=qg.auth(qg.admin),
    )
    assert changed.json()["watched"] == ["trunk", "release"]
    bad = await qg.http.patch(
        f"/api/v1/admin/repositories/{repository['id']}",
        json={"gate": "sometimes"},
        headers=qg.auth(qg.admin),
    )
    assert bad.status_code == 422


async def test_a_token_for_an_unknown_repository_is_refused(qg: Controller) -> None:
    answer = await qg.post(
        "/api/v1/admin/tokens", {"name": "ci", "repositories": ["no/such"], "modes": ["check"]}
    )
    assert answer.status_code == 422


async def test_an_unknown_rules_ref_is_422_with_the_platforms_words(qg: Controller) -> None:
    await qg.setup_repository()
    answer = await qg.http.put(
        "/api/v1/admin/rules",
        json={"connection": "forge", "repository": "acme/house-rules", "ref": "v9"},
        headers=qg.auth(qg.admin),
    )
    assert answer.status_code == 422
    assert "commit does not exist: v9" in answer.text


async def test_a_new_rules_commit_queues_full_runs_and_the_same_one_does_not(
    qg: Controller,
) -> None:
    repository = await qg.setup_repository()
    qg.platforms.by_name["acme/app"].refs["main"] = "m" * 40
    store = qg.app.state.controller.store

    def full_runs() -> list[str]:
        return [r.rules_sha for r in store.runs(repository["id"]) if r.mode == "full"]

    rules = qg.platforms.by_name["acme/house-rules"]
    rules.refs["v1-again"] = "1" * 40
    rules.refs["v2"] = "2" * 40
    for ref in ("v1-again", "v2"):
        answer = await qg.http.put(
            "/api/v1/admin/rules",
            json={"connection": "forge", "repository": "acme/house-rules", "ref": ref},
            headers=qg.auth(qg.admin),
        )
        assert answer.status_code == 200
    assert full_runs() == ["2" * 40]
    shown = (await qg.http.get("/api/v1/admin/rules", headers=qg.auth(qg.admin))).json()
    assert shown == {
        "connection": "forge",
        "repository": "acme/house-rules",
        "ref": "v2",
        "sha": "2" * 40,
    }
