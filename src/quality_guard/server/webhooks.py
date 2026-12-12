"""Webhooks from GitHub, GitLab and Forgejo/Gitea.

A pull request that gets new code or a new title starts a check. A push to a watched
branch starts a full run; a push to any other branch starts a check against the default
branch. Everything else is answered with 204 and starts nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from quality_guard.platforms.base import PlatformError
from quality_guard.server.auth import controller_of
from quality_guard.server.runs import RunError, Runs
from quality_guard.server.store import Mode, Repository

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])

MAX_BODY = 5_000_000
_ZERO = "0" * 40
_GITHUB_ACTIONS = {"opened", "synchronize", "reopened", "edited", "ready_for_review"}
_FORGEJO_ACTIONS = {"opened", "synchronized", "reopened", "edited"}
_GITLAB_ACTIONS = {"open", "reopen", "update"}
_CODE_OR_TITLE = {"title", "base", "target_branch"}


@dataclass(frozen=True)
class Wanted:
    """A run a webhook asks for."""

    mode: Mode
    sha: str
    branch: str
    base: str = ""
    pr: int | None = None
    titles: tuple[str, ...] = field(default_factory=tuple)


def _signed(secret: str, body: bytes, given: str) -> bool:
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(given) and hmac.compare_digest(expected, given.removeprefix("sha256="))


def _verified(kind: str, secret: str, request: Request, body: bytes) -> bool:
    headers = request.headers
    if kind == "github":
        return _signed(secret, body, headers.get("x-hub-signature-256", ""))
    if kind == "gitlab":
        given = headers.get("x-gitlab-token", "")
        return bool(given) and hmac.compare_digest(given.encode(), secret.encode())
    given = headers.get("x-forgejo-signature") or headers.get("x-gitea-signature") or ""
    return _signed(secret, body, given)


def _event(kind: str, request: Request) -> str:
    headers = request.headers
    if kind == "github":
        return headers.get("x-github-event", "")
    if kind == "gitlab":
        named = {"Merge Request Hook": "pull_request", "Push Hook": "push"}
        return named.get(headers.get("x-gitlab-event", ""), "")
    return headers.get("x-forgejo-event") or headers.get("x-gitea-event") or ""


def _push(repository: Repository, payload: dict[str, Any]) -> Wanted | None:
    ref, sha = str(payload.get("ref", "")), str(payload.get("after", ""))
    if not ref.startswith("refs/heads/") or not sha or sha == _ZERO or payload.get("deleted"):
        return None
    branch = ref.removeprefix("refs/heads/")
    if branch in repository.watched:
        return Wanted("full", sha, branch)
    return Wanted("check", sha, branch, base=repository.default_branch)


def _changes_code_or_title(payload: dict[str, Any]) -> bool:
    return bool(_CODE_OR_TITLE & set(payload.get("changes") or {}))


def _pull_request(kind: str, payload: dict[str, Any]) -> Wanted | None:
    if kind == "gitlab":
        item = payload.get("object_attributes") or {}
        action = item.get("action", "")
        if action not in _GITLAB_ACTIONS:
            return None
        if action == "update" and not (item.get("oldrev") or _changes_code_or_title(payload)):
            return None
        return Wanted(
            "check",
            str((item.get("last_commit") or {}).get("id", "")),
            str(item.get("source_branch", "")),
            base=str(item.get("target_branch", "")),
            pr=int(item["iid"]),
            titles=(str(item.get("title", "")),),
        )
    action = payload.get("action", "")
    if action not in (_GITHUB_ACTIONS if kind == "github" else _FORGEJO_ACTIONS):
        return None
    if action == "edited" and not _changes_code_or_title(payload):
        return None
    pull = payload.get("pull_request") or {}
    return Wanted(
        "check",
        str(pull["head"]["sha"]),
        str(pull["head"].get("ref", "")),
        base=str(pull["base"]["ref"]),
        pr=int(payload.get("number") or pull["number"]),
        titles=(str(pull.get("title", "")),),
    )


def wanted(kind: str, event: str, repository: Repository, payload: dict[str, Any]) -> Wanted | None:
    """The run an event asks for, or None."""
    try:
        if event == "push":
            return _push(repository, payload)
        if event == "pull_request":
            return _pull_request(kind, payload)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return None


@router.post("/{repository_id}", status_code=status.HTTP_202_ACCEPTED, response_model=None)
async def receive(request: Request, repository_id: int) -> Response:
    controller = controller_of(request)
    repository = controller.store.repository(repository_id)
    if repository is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such repository")
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "the delivery is too large")
    connection = controller.store.connection(repository.connection_id)
    kind = connection.kind if connection else ""
    if not _verified(kind, controller.store.webhook_secret(repository.id), request, body):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "the signature does not match")
    if not repository.enabled:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    try:
        payload = json.loads(body)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "the delivery is not JSON") from error
    asked = (
        wanted(kind, _event(kind, request), repository, payload)
        if isinstance(payload, dict)
        else None
    )
    if asked is None or not asked.sha:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    runs: Runs = request.app.state.runs
    try:
        run = await runs.request(
            repository,
            asked.mode,
            asked.sha,
            base=asked.base,
            branch=asked.branch,
            pr=asked.pr,
            titles=asked.titles,
        )
    except RunError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except PlatformError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
    return JSONResponse({"run": run.id}, status_code=status.HTTP_202_ACCEPTED)
