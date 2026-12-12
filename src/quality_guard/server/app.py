"""Puts the controller together. Shape from repo-guard 568ca0f (server/app.py)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from quality_guard import __version__
from quality_guard.clock import Clock, utc_now
from quality_guard.platforms.factory import PlatformFactory, build_platform
from quality_guard.server import admin_api, local_runner, runner_api, runs_api, webhooks
from quality_guard.server.runs import Runs
from quality_guard.server.state import open_controller

MAX_BODY_BYTES = 8_000_000
# A runner's result: up to MAX_FINDINGS findings and as many trial findings.
MAX_RESULT_BYTES = 48_000_000
_RESULT = re.compile(r"/runner/v1/runs/\d+/complete")
SWEEP_EVERY = 60.0  # seconds; requeues runs of silent runners, retries statuses
log = logging.getLogger(__name__)
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def create_app(
    data: Path,
    *,
    platforms: PlatformFactory = build_platform,
    clock: Clock = utc_now,
    public_url: str = "",
    sweep_every: float = SWEEP_EVERY,
) -> FastAPI:
    """The controller on the data directory. ``public_url`` is where people reach it."""
    controller = open_controller(data, platforms, clock, public_url)
    runs = Runs(controller)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        sweeping = asyncio.create_task(_sweep(runs, sweep_every))
        try:
            yield
        finally:
            sweeping.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeping

    app = FastAPI(
        title="quality-guard",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.controller = controller
    app.state.runs = runs

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if "transfer-encoding" in request.headers:
            # Without a length the limit could only be checked after reading the body.
            return JSONResponse({"detail": "the request needs a length"}, status_code=411)
        length = request.headers.get("content-length", "0")
        limit = MAX_RESULT_BYTES if _RESULT.fullmatch(request.url.path) else MAX_BODY_BYTES
        if not length.isdigit() or int(length) > limit:
            return JSONResponse({"detail": "the request is too large"}, status_code=413)
        response = await call_next(request)
        for name, value in _HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    app.include_router(admin_api.router)
    app.include_router(runs_api.router)
    app.include_router(webhooks.router)
    app.include_router(runner_api.router)
    app.include_router(local_runner.router)
    return app


async def _sweep(runs: Runs, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            await runs.sweep()
        except Exception:
            # One failed sweep (a platform that is down) must not end the next ones.
            log.exception("the sweep failed")
