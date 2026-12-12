"""Setting up the controller: connections, repositories, runners, tokens and rules.

Secrets are shown once, in the answer that creates them, and never again.
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from quality_guard.platforms.base import PlatformError, PlatformKind
from quality_guard.secretbox import new_token, token_hash
from quality_guard.server.auth import Admin, controller_of
from quality_guard.server.runs import Runs
from quality_guard.server.state import Controller, Rules
from quality_guard.server.store import Repository

router = APIRouter(prefix="/api/v1/admin", dependencies=[Admin], tags=["admin"])

Gate = Literal["", "new-findings", "touched-files-clean", "all-clean"]
Name = Field(min_length=1, max_length=200)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewConnection(_Body):
    name: str = Name
    kind: PlatformKind
    base_url: str = Field(pattern=r"^https?://", max_length=500)
    token: str = Field(min_length=1, max_length=10_000)
    ca_pem: str = ""


class NewRepository(_Body):
    connection: str
    full_name: str = Name
    watched: list[str] = []
    gate: Gate = ""
    overrides_from: Literal["head", "base"] = "head"
    prepare: bool = True


class RepositoryChange(_Body):
    watched: list[str] | None = None
    gate: Gate | None = None
    overrides_from: Literal["head", "base"] | None = None
    prepare: bool | None = None
    enabled: bool | None = None


class NewRunner(_Body):
    name: str = Name


class NewToken(_Body):
    name: str = Name
    repositories: list[str] = Field(min_length=1)
    modes: list[Literal["check", "full"]] = Field(min_length=1)


class RulesChoice(_Body):
    connection: str
    repository: str = Name
    ref: str = Field(min_length=1, max_length=250)


def _conflict(what: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, f"{what} exists already")


def _connection_id(controller: Controller, name: str) -> int:
    for connection in controller.store.connections():
        if connection.name == name:
            return connection.id
    raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"no connection named {name!r}")


def _repository(controller: Controller, repository: Repository) -> dict[str, Any]:
    connection = controller.store.connection(repository.connection_id)
    return {
        "id": repository.id,
        "connection": connection.name if connection else "",
        "full_name": repository.full_name,
        "default_branch": repository.default_branch,
        "watched": list(repository.watched),
        "gate": repository.gate,
        "overrides_from": repository.overrides_from,
        "prepare": repository.prepare,
        "enabled": repository.enabled,
        "webhook_url": f"{controller.public_url.rstrip('/')}/api/v1/webhooks/{repository.id}",
    }


@router.post("/connections", status_code=status.HTTP_201_CREATED)
async def add_connection(request: Request, body: NewConnection) -> dict[str, Any]:
    store = controller_of(request).store
    try:
        made = store.add_connection(
            body.name, body.kind.value, body.base_url, body.token, body.ca_pem
        )
    except sqlite3.IntegrityError as error:
        raise _conflict("a connection of that name") from error
    return {"id": made, "name": body.name, "kind": body.kind, "base_url": body.base_url}


@router.get("/connections")
async def list_connections(request: Request) -> list[dict[str, Any]]:
    return [
        {"id": c.id, "name": c.name, "kind": c.kind, "base_url": c.base_url}
        for c in controller_of(request).store.connections()
    ]


@router.post("/repositories", status_code=status.HTTP_201_CREATED)
async def add_repository(request: Request, body: NewRepository) -> dict[str, Any]:
    controller = controller_of(request)
    connection_id = _connection_id(controller, body.connection)
    platform = controller.platform_for(connection_id, body.full_name)
    try:
        info = await platform.repository()
    except PlatformError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    finally:
        await platform.aclose()
    hook = secrets.token_urlsafe(32)
    try:
        made = controller.store.add_repository(
            connection_id,
            body.full_name,
            info.default_branch,
            webhook_secret=hook,
            watched=body.watched,
            gate=body.gate,
            overrides_from=body.overrides_from,
            prepare=body.prepare,
        )
    except sqlite3.IntegrityError as error:
        raise _conflict("this repository") from error
    return _repository(controller, made) | {"webhook_secret": hook}


@router.get("/repositories")
async def list_repositories(request: Request) -> list[dict[str, Any]]:
    controller = controller_of(request)
    return [_repository(controller, r) for r in controller.store.repositories()]


@router.patch("/repositories/{repository_id}")
async def change_repository(
    request: Request, repository_id: int, body: RepositoryChange
) -> dict[str, Any]:
    controller = controller_of(request)
    if controller.store.repository(repository_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such repository")
    controller.store.update_repository(
        repository_id, **body.model_dump(exclude_none=True, exclude_unset=True)
    )
    changed = controller.store.repository(repository_id)
    assert changed is not None
    return _repository(controller, changed)


@router.post("/runners", status_code=status.HTTP_201_CREATED)
async def add_runner(request: Request, body: NewRunner) -> dict[str, Any]:
    token = new_token("qgr_")
    try:
        made = controller_of(request).store.create_runner(body.name, token_hash(token))
    except sqlite3.IntegrityError as error:
        raise _conflict("a runner of that name") from error
    return {"id": made, "name": body.name, "token": token}


@router.get("/runners")
async def list_runners(request: Request) -> list[dict[str, Any]]:
    return [
        {
            "id": r.id,
            "name": r.name,
            "version": r.version,
            "last_seen_at": r.last_seen_at.isoformat() if r.last_seen_at else None,
        }
        for r in controller_of(request).store.runners()
    ]


@router.delete("/runners/{runner_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_runner(request: Request, runner_id: int) -> Response:
    controller_of(request).store.delete_runner(runner_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/tokens", status_code=status.HTTP_201_CREATED)
async def add_token(request: Request, body: NewToken) -> dict[str, Any]:
    store = controller_of(request).store
    ids = []
    for name in body.repositories:
        found = store.repositories(name)
        if not found:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"no repository {name!r}")
        ids += [r.id for r in found]
    token = new_token("qgp_")
    try:
        made = store.create_token(body.name, token_hash(token), ids, body.modes)
    except sqlite3.IntegrityError as error:
        raise _conflict("a token of that name") from error
    return {"id": made, "name": body.name, "token": token}


@router.get("/tokens")
async def list_tokens(request: Request) -> list[dict[str, Any]]:
    store = controller_of(request).store
    names = {r.id: r.full_name for r in store.repositories()}
    return [
        {
            "id": t.id,
            "name": t.name,
            "repositories": sorted(names.get(i, "") for i in t.repositories),
            "modes": sorted(t.modes),
        }
        for t in store.tokens()
    ]


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_token(request: Request, token_id: int) -> Response:
    controller_of(request).store.delete_token(token_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _rules(controller: Controller) -> dict[str, Any]:
    rules = controller.rules()
    if rules is None:
        return {}
    connection = controller.store.connection(rules.connection_id)
    return {
        "connection": connection.name if connection else "",
        "repository": rules.repository,
        "ref": rules.ref,
        "sha": rules.sha,
    }


@router.put("/rules")
async def choose_rules(request: Request, body: RulesChoice) -> dict[str, Any]:
    """Moves every run to the house rules at ``ref``; a new commit means new baselines."""
    controller = controller_of(request)
    connection_id = _connection_id(controller, body.connection)
    platform = controller.platform_for(connection_id, body.repository)
    try:
        sha = await platform.resolve(body.ref)
        clone_url = (await platform.repository()).clone_url
    except PlatformError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    finally:
        await platform.aclose()
    if controller.set_rules(Rules(connection_id, body.repository, body.ref, sha, clone_url)):
        runs: Runs = request.app.state.runs
        await runs.queue_full_all()
    return _rules(controller)


@router.get("/rules")
async def show_rules(request: Request) -> dict[str, Any]:
    return _rules(controller_of(request))
