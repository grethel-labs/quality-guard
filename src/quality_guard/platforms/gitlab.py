"""GitLab.com and self-managed GitLab, through the REST API v4.

Copied from repo-guard 568ca0f (platforms/gitlab.py), cut down.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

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

# GitLab has no "error" state for a commit status.
_STATES = {"pending": "pending", "success": "success", "failure": "failed", "error": "failed"}


class GitLab:
    kind = PlatformKind.GITLAB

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
            base_url.rstrip("/") + "/api/v4", {"PRIVATE-TOKEN": token}, ca_pem, transport
        )
        self._token = token
        self._project = f"projects/{quote(full_name, safe='')}"

    async def aclose(self) -> None:
        await self._api.aclose()

    async def credential(self) -> Credential:
        return Credential("oauth2", self._token)

    async def repository(self) -> RepositoryInfo:
        body = await self._api.get(self._project)
        return RepositoryInfo(
            body["path_with_namespace"],
            body.get("default_branch") or "",
            body["http_url_to_repo"],
            body["web_url"],
        )

    async def resolve(self, ref: str) -> str:
        path = f"{self._project}/repository/commits/{quote(ref, safe='')}"
        return str((await self._api.get(path))["id"])

    async def pull_request(self, number: int) -> PullRequest:
        return _merge_request(await self._api.get(f"{self._project}/merge_requests/{number}"))

    def head_ref(self, number: int) -> str:
        return f"refs/merge-requests/{number}/head"

    async def set_status(
        self, sha: str, context: str, state: StatusState, description: str, url: str
    ) -> None:
        await self._api.post(
            f"{self._project}/statuses/{sha}",
            json={
                "state": _STATES[state],
                "name": context,
                "description": short(description),
                "target_url": url,
            },
        )


def _merge_request(item: dict[str, Any]) -> PullRequest:
    states = {"opened": PrState.OPEN, "locked": PrState.OPEN, "merged": PrState.MERGED}
    return PullRequest(
        number=item["iid"],
        title=item["title"],
        url=item["web_url"],
        branch=item["source_branch"],
        base=item["target_branch"],
        head_sha=item.get("sha") or "",
        base_sha=(item.get("diff_refs") or {}).get("base_sha") or "",
        state=states.get(item["state"], PrState.CLOSED),
    )
