"""Who may call the controller: the administrator, a runner, a pipeline."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from quality_guard.secretbox import token_hash
from quality_guard.server.state import Controller
from quality_guard.server.store import PipelineToken, RunnerRow


def controller_of(request: Request) -> Controller:
    found: Controller = request.app.state.controller
    return found


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _known_elsewhere(controller: Controller, hashed: str) -> bool:
    store = controller.store
    return store.runner_by_token(hashed) is not None or store.token_by_hash(hashed) is not None


async def require_admin(request: Request) -> None:
    controller = controller_of(request)
    token = _bearer(request)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "a token is needed")
    hashed = token_hash(token)
    if secrets.compare_digest(hashed, controller.admin_hash()):
        return
    if _known_elsewhere(controller, hashed):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this token may not do that")
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "the token is not valid")


async def require_runner(request: Request) -> RunnerRow:
    token = _bearer(request)
    runner = controller_of(request).store.runner_by_token(token_hash(token)) if token else None
    if runner is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "the runner token is not valid")
    return runner


async def require_pipeline(request: Request) -> PipelineToken:
    """A pipeline token. Which repository and mode it may use is checked by the route."""
    token = _bearer(request)
    found = controller_of(request).store.token_by_hash(token_hash(token)) if token else None
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "the pipeline token is not valid")
    return found


Admin = Depends(require_admin)
CallingRunner = Annotated[RunnerRow, Depends(require_runner)]
CallingPipeline = Annotated[PipelineToken, Depends(require_pipeline)]
