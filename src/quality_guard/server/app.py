"""Puts the controller together. Shape from repo-guard 568ca0f (server/app.py)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from quality_guard import __version__
from quality_guard.clock import Clock, utc_now
from quality_guard.platforms.factory import PlatformFactory, build_platform
from quality_guard.server import admin_api, runner_api, runs_api, webhooks
from quality_guard.server.runs import Runs
from quality_guard.server.state import open_controller

MAX_BODY_BYTES = 8_000_000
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
) -> FastAPI:
    """The controller on the data directory. ``public_url`` is where people reach it."""
    controller = open_controller(data, platforms, clock, public_url)
    app = FastAPI(
        title="quality-guard",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.controller = controller
    app.state.runs = Runs(controller)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        length = request.headers.get("content-length", "0")
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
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
    return app
