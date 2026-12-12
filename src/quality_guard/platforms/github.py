"""GitHub and GitHub Enterprise Server, through the REST API.

Copied from repo-guard 568ca0f (platforms/github.py), token only, cut down.
"""

from __future__ import annotations

from typing import Any

import httpx

from quality_guard.platforms.base import (
    Api,
    Credential,
    PlatformKind,
    PrState,
    PullRequest,
    RepositoryInfo,
    StatusState,
    short,
)

API_VERSION = "2022-11-28"


class GitHub:
    kind = PlatformKind.GITHUB

    def __init__(
        self,
        base_url: str,
        full_name: str,
        *,
        token: str,
        ca_pem: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api = Api(
            base_url,
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "Authorization": f"Bearer {token}",
            },
            ca_pem,
            transport,
        )
        self._token = token
        self._repo = f"repos/{full_name}"

    async def aclose(self) -> None:
        await self._api.aclose()

    async def credential(self) -> Credential:
        return Credential("x-access-token", self._token)

    async def repository(self) -> RepositoryInfo:
        body = await self._api.get(self._repo)
        return RepositoryInfo(
            body["full_name"], body["default_branch"], body["clone_url"], body["html_url"]
        )

    async def resolve(self, ref: str) -> str:
        return str((await self._api.get(f"{self._repo}/commits/{ref}"))["sha"])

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
    if pull.get("merged") or pull.get("merged_at"):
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
