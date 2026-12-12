"""The runner that runs beside the controller, as in an OpsTend application.

Both get the same token from their surroundings (an environment variable). The
controller registers it as the runner named ``local``; a new token replaces the old.

The runner learns the controller's own authority over the network, without a shared
folder: the controller answers with the authority's certificate and a proof, an HMAC
of it under the token. Only who knows the token can make that proof, so a runner that
fetched it without checking the certificate can still tell the real authority from
another (see `runner.client.fetch_authority`).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from quality_guard.secretbox import token_hash
from quality_guard.server.store import Store
from quality_guard.wire import authority_proof

__all__ = ["LOCAL_RUNNER", "Authority", "authority_proof", "register_local_runner", "router"]

LOCAL_RUNNER = "local"
MIN_TOKEN_CHARS = 24

router = APIRouter(prefix="/runner/v1", tags=["runner"])


class Authority(BaseModel):
    """The controller's own authority, for the runner beside it."""

    ca_pem: str
    proof: str  # hex HMAC-SHA256 under the runner's token, see `wire.authority_proof`


def register_local_runner(store: Store, token: str) -> None:
    """Makes ``token`` the token of the runner ``local``. Keeps the runner if it has it."""
    if len(token) < MIN_TOKEN_CHARS:
        raise ValueError(f"the runner's token needs at least {MIN_TOKEN_CHARS} characters")
    hashed = token_hash(token)
    found = store.runner_by_token(hashed)
    if found is not None and found.name == LOCAL_RUNNER:
        return
    for runner in store.runners():
        if runner.name == LOCAL_RUNNER:
            store.delete_runner(runner.id)
    store.create_runner(LOCAL_RUNNER, hashed)


@router.get("/authority")
async def authority(request: Request) -> Authority:
    """The authority and its proof; only on a controller started with ``--local-runner``
    and its own authority."""
    found: Authority | None = getattr(request.app.state, "authority", None)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no authority is handed to a runner here")
    return found
