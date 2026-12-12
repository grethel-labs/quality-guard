import copy
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from quality_guard.server.store import Run
from server_helpers import Controller, controller

PAYLOADS = Path(__file__).parent / "fixtures" / "webhooks"
KINDS = ("github", "gitlab", "forgejo")
EVENTS = {
    "github": {"pull_request": "pull_request", "push": "push"},
    "gitlab": {"pull_request": "Merge Request Hook", "push": "Push Hook"},
    "forgejo": {"pull_request": "pull_request", "push": "push"},
}
ZERO = "0" * 40


class Hook:
    def __init__(self, qg: Controller, kind: str, repository: dict[str, Any]) -> None:
        self.qg = qg
        self.kind = kind
        self.id = repository["id"]
        self.secret = repository["webhook_secret"]

    def payload(self, event: str) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads((PAYLOADS / f"{self.kind}-{event}.json").read_text())
        return loaded

    async def send(
        self,
        event: str,
        payload: Any,
        *,
        secret: str | None = None,
        header: str | None = None,
        raw: bytes | None = None,
    ) -> httpx.Response:
        body = raw if raw is not None else json.dumps(payload).encode()
        key = (self.secret if secret is None else secret).encode()
        signature = hmac.new(key, body, hashlib.sha256).hexdigest()
        name = EVENTS[self.kind].get(event, event)
        if self.kind == "github":
            headers = {"X-GitHub-Event": name, "X-Hub-Signature-256": f"sha256={signature}"}
        elif self.kind == "gitlab":
            headers = {"X-Gitlab-Event": name, "X-Gitlab-Token": key.decode()}
        else:
            headers = {"X-Forgejo-Event": name, header or "X-Forgejo-Signature": signature}
        if secret == "":
            headers = {k: v for k, v in headers.items() if "Event" in k}
        return await self.qg.http.post(
            f"/api/v1/webhooks/{self.id}",
            content=body,
            headers={**headers, "Content-Type": "application/json"},
        )

    def runs(self) -> list[Run]:
        return list(reversed(self.qg.app.state.controller.store.runs(self.id)))


@pytest.fixture(params=KINDS)
async def hook(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Hook]:
    kind = str(request.param)
    async with controller(tmp_path / "data") as qg:
        await qg.setup_repository("acme/seed")
        await qg.post(
            "/api/v1/admin/connections",
            {"name": kind, "kind": kind, "base_url": "https://x.example", "token": "t"},
        )
        made = await qg.post(
            "/api/v1/admin/repositories",
            {"connection": kind, "full_name": "acme/app", "gate": "all-clean"},
        )
        yield Hook(qg, kind, made.json())


async def test_a_pull_request_starts_a_check_with_its_title(hook: Hook) -> None:
    answer = await hook.send("pull_request", hook.payload("pull_request"))
    assert answer.status_code == 202
    [run] = hook.runs()
    assert answer.json() == {"run": run.id}
    assert (run.mode, run.sha, run.base, run.pr) == ("check", "a" * 40, "main", 7)
    assert run.titles == ("feat: add x",)
    assert run.branch == "topic"


async def test_a_push_to_a_watched_branch_starts_a_full_run(hook: Hook) -> None:
    answer = await hook.send("push", hook.payload("push"))
    assert answer.status_code == 202
    [run] = hook.runs()
    assert (run.mode, run.sha, run.branch) == ("full", "c" * 40, "main")


async def test_a_push_to_another_branch_starts_a_check_against_the_default_branch(
    hook: Hook,
) -> None:
    payload = hook.payload("push")
    payload["ref"] = "refs/heads/topic"
    assert (await hook.send("push", payload)).status_code == 202
    [run] = hook.runs()
    assert (run.mode, run.sha, run.base, run.branch) == ("check", "c" * 40, "main", "topic")
    assert run.fetch_ref == "refs/heads/topic"


@pytest.mark.parametrize("secret", ["wrong", ""])
async def test_a_wrong_or_missing_signature_is_401(hook: Hook, secret: str) -> None:
    for event in ("pull_request", "push"):
        answer = await hook.send(event, hook.payload(event), secret=secret)
        assert answer.status_code == 401
    assert hook.runs() == []


def _closed(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    changed = copy.deepcopy(payload)
    if kind == "gitlab":
        changed["object_attributes"]["action"] = "close"
    else:
        changed["action"] = "closed"
    return changed


def _body_edited(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    changed = copy.deepcopy(payload)
    if kind == "gitlab":
        changed["object_attributes"]["action"] = "update"
        changed["changes"] = {"description": {"previous": "a", "current": "b"}}
    else:
        changed["action"] = "edited"
        changed["changes"] = {"body": {"from": "a"}}
    return changed


def _with(payload: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {**payload, **values}


async def test_events_that_change_no_code_are_204_and_start_nothing(hook: Hook) -> None:
    pull_request, push = hook.payload("pull_request"), hook.payload("push")
    ignored = [
        ("pull_request", _closed(hook.kind, pull_request)),
        ("pull_request", _body_edited(hook.kind, pull_request)),
        ("push", _with(push, ref="refs/tags/v1.0")),
        ("push", _with(push, after=ZERO, deleted=True)),
        ("issues", {"action": "opened"}),
    ]
    for event, payload in ignored:
        answer = await hook.send(event, payload)
        assert answer.status_code == 204, (event, payload)
    assert hook.runs() == []


async def test_a_title_edit_starts_a_new_check(hook: Hook) -> None:
    payload = hook.payload("pull_request")
    if hook.kind == "gitlab":
        payload["object_attributes"] |= {"action": "update", "title": "feat: better"}
        payload["changes"] = {"title": {"previous": "feat: add x", "current": "feat: better"}}
    else:
        payload["action"] = "edited"
        payload["pull_request"]["title"] = "feat: better"
        payload["changes"] = {"title": {"from": "feat: add x"}}
    assert (await hook.send("pull_request", payload)).status_code == 202
    assert hook.runs()[0].titles == ("feat: better",)


async def test_a_body_over_five_megabytes_is_413(hook: Hook) -> None:
    raw = b'{"x": "' + b"a" * 5_000_001 + b'"}'
    answer = await hook.send("push", None, raw=raw)
    assert answer.status_code == 413
    assert hook.runs() == []


async def test_a_body_without_a_length_is_refused_before_it_is_read(hook: Hook) -> None:
    sent: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(3):
            sent.append(1)
            yield b"a" * 1000

    answer = await hook.qg.http.post(
        f"/api/v1/webhooks/{hook.id}",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 411
    assert hook.runs() == []


async def test_a_large_result_from_a_runner_is_not_cut_off_by_the_size_limit(
    hook: Hook,
) -> None:
    answer = await hook.qg.http.post(
        "/runner/v1/runs/1/complete",
        content=b"x" * 9_000_000,
        headers={"Content-Type": "application/json", "Authorization": "Bearer qgr_wrong"},
    )
    assert answer.status_code != 413  # it is read; that it is no JSON is the next answer


async def test_an_unknown_repository_is_404(hook: Hook) -> None:
    hook.id = 999
    assert (await hook.send("push", hook.payload("push"))).status_code == 404


async def test_gitea_signs_with_its_own_header(hook: Hook) -> None:
    if hook.kind != "forgejo":
        pytest.skip("Forgejo and Gitea only")
    answer = await hook.send("push", hook.payload("push"), header="X-Gitea-Signature")
    assert answer.status_code == 202
