"""Forgejo and Gitea, through their API v1 (the two share it).

Copied from repo-guard 568ca0f (platforms/forgejo.py), cut down.
"""

from __future__ import annotations

from typing import Any

import httpx

from quality_guard.platforms.base import (
    Api,
    Credential,
    PlatformError,
    PlatformKind,
    PrState,
    PullRequest,
    RepositoryInfo,
    StatusState,
    short,
)


class Forgejo:
    def __init__(
        self,
        base_url: str,
        full_name: str,
        *,
        token: str,
        kind: PlatformKind = PlatformKind.FORGEJO,
        ca_pem: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.kind = kind
        self._api = Api(
            base_url.rstrip("/") + "/api/v1", {"Authorization": f"token {token}"}, ca_pem, transport
        )
        self._token = token
        self._repo = f"repos/{full_name}"

    async def aclose(self) -> None:
        await self._api.aclose()

    async def credential(self) -> Credential:
        return Credential("quality-guard", self._token)

    async def repository(self) -> RepositoryInfo:
        body = await self._api.get(self._repo)
        return RepositoryInfo(
            body["full_name"],
            body.get("default_branch") or "",
            body["clone_url"],
            body["html_url"],
        )

    async def resolve(self, ref: str) -> str:
        # The commit list starts at any branch, tag or commit; its first entry is that commit.
        commits = await self._api.get(
            f"{self._repo}/commits",
            params={
                "sha": ref,
                "limit": 1,
                "stat": "false",
                "verification": "false",
                "files": "false",
            },
        )
        if not commits:
            raise PlatformError(404, f"no commit for {ref!r}")
        return str(commits[0]["sha"])

    async def pull_request(self, number: int) -> PullRequest:
        return _pull_request(await self._api.get(f"{self._repo}/pulls/{number}"))

    def head_ref(self, number: int) -> str:
        return f"refs/pull/{number}/head"

    async def set_status(
        self, sha: str, context: str, state: StatusState, description: str, url: str
    ) -> None:
        await self._api.post(
            f"{self._repo}/statuses/{sha}",
            json={
                "state": state,
                "context": context,
                "description": short(description),
                "target_url": url,
            },
        )


def _pull_request(pull: dict[str, Any]) -> PullRequest:
    if pull.get("merged"):
        state = PrState.MERGED
    elif pull["state"] == "open":
        state = PrState.OPEN
    else:
        state = PrState.CLOSED
    return PullRequest(
        number=pull["number"],
        title=pull["title"],
        url=pull["html_url"],
        branch=pull["head"]["ref"],
        base=pull["base"]["ref"],
        head_sha=pull["head"]["sha"],
        base_sha=pull["base"].get("sha") or "",
        state=state,
    )
