"""A controller in memory, reached through its ASGI interface."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from fake_platform import FakePlatforms
from fakes import FakeClock
from quality_guard.server.app import create_app


@dataclass
class Controller:
    app: FastAPI
    http: httpx.AsyncClient
    admin: str
    platforms: FakePlatforms
    clock: FakeClock
    data: Path

    def auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    async def post(self, path: str, body: Any, token: str | None = None) -> httpx.Response:
        return await self.http.post(path, json=body, headers=self.auth(token or self.admin))

    async def setup_repository(self, full_name: str = "acme/app", **more: Any) -> dict[str, Any]:
        """A connection, the rules at v1 and one repository; returns the repository."""
        rules = self.platforms("forgejo", "", "acme/house-rules")
        rules.refs["v1"] = "1" * 40
        if not await self._exists("connections", "forge"):
            await self.post(
                "/api/v1/admin/connections",
                {
                    "name": "forge",
                    "kind": "forgejo",
                    "base_url": "https://git.example",
                    "token": "platform-token",
                },
            )
            await self.http.put(
                "/api/v1/admin/rules",
                json={"connection": "forge", "repository": "acme/house-rules", "ref": "v1"},
                headers=self.auth(self.admin),
            )
        answer = await self.post(
            "/api/v1/admin/repositories", {"connection": "forge", "full_name": full_name, **more}
        )
        assert answer.status_code == 201, answer.text
        return dict(answer.json())

    async def _exists(self, kind: str, name: str) -> bool:
        listed = await self.http.get(f"/api/v1/admin/{kind}", headers=self.auth(self.admin))
        return any(item["name"] == name for item in listed.json())


@asynccontextmanager
async def controller(data: Path) -> AsyncIterator[Controller]:
    platforms = FakePlatforms()
    clock = FakeClock()
    app = create_app(data, platforms=platforms, clock=clock, public_url="https://qg.example")
    admin = (data / "admin-token").read_text().strip()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://qg.example") as http:
        try:
            yield Controller(app, http, admin, platforms, clock, data)
        finally:
            app.state.controller.close()
