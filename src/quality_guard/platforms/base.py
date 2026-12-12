"""What the controller needs from a platform, for one repository.

Copied from repo-guard 568ca0f (platforms/base.py) and cut down to what quality-guard uses.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol

import httpx

MAX_PAGES = 20
TIMEOUT = httpx.Timeout(30.0)
MAX_DESCRIPTION = 140  # GitHub refuses longer status descriptions

StatusState = Literal["pending", "success", "failure", "error"]


class PlatformKind(StrEnum):
    GITHUB = "github"
    GITLAB = "gitlab"
    FORGEJO = "forgejo"
    GITEA = "gitea"


class PrState(StrEnum):
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class PlatformError(Exception):
    """The platform refused a request or answered with something unexpected."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}" if status else message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class RepositoryInfo:
    full_name: str
    default_branch: str
    clone_url: str
    web_url: str


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    url: str
    branch: str
    base: str
    head_sha: str
    base_sha: str
    state: PrState


@dataclass(frozen=True)
class Credential:
    """What git needs to clone over HTTPS."""

    username: str
    token: str
    expires_at: datetime | None = None


class Platform(Protocol):
    kind: PlatformKind

    async def repository(self) -> RepositoryInfo: ...

    async def resolve(self, ref: str) -> str:
        """The full commit id of a branch, a tag (also an annotated one) or a commit."""
        ...

    async def pull_request(self, number: int) -> PullRequest: ...

    def head_ref(self, number: int) -> str:
        """The ref that carries the head of a pull request, also one from a fork."""
        ...

    async def set_status(
        self, sha: str, context: str, state: StatusState, description: str, url: str
    ) -> None: ...

    async def credential(self) -> Credential: ...

    async def aclose(self) -> None: ...


def short(description: str) -> str:
    """A status description the platforms accept."""
    return description[:MAX_DESCRIPTION]


class Api:
    """An HTTP client for one platform: JSON in and out, errors as ``PlatformError``."""

    def __init__(
        self,
        base_url: str,
        headers: dict[str, str],
        ca_pem: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        verify: ssl.SSLContext | bool = True
        if ca_pem:
            verify = ssl.create_default_context(cadata=ca_pem)
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"User-Agent": "quality-guard", **headers},
            timeout=TIMEOUT,
            verify=verify,
            transport=transport,
        )

    @property
    def headers(self) -> httpx.Headers:
        return self._client.headers

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        accept: tuple[int, ...] = (),
    ) -> httpx.Response:
        """Sends a request. Statuses below 400 and those in ``accept`` are returned."""
        try:
            response = await self._client.request(
                method, path.lstrip("/"), params=params, json=json, headers=headers
            )
        except httpx.HTTPError as error:
            raise PlatformError(0, f"{type(error).__name__}: {error}") from error
        if response.status_code >= 400 and response.status_code not in accept:
            raise PlatformError(response.status_code, error_message(response))
        return response

    async def get(self, path: str, **kwargs: Any) -> Any:
        return (await self.request("GET", path, **kwargs)).json()

    async def post(self, path: str, json: Any = None, **kwargs: Any) -> Any:
        response = await self.request("POST", path, json=json, **kwargs)
        return response.json() if response.content else None

    async def text(self, path: str, **kwargs: Any) -> str | None:
        """The body as text, or None for 404."""
        response = await self.request("GET", path, accept=(404,), **kwargs)
        return None if response.status_code == 404 else response.text


def error_message(response: httpx.Response) -> str:
    """The platform's own words for an error, shortened."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict):
        message = body.get("message") or body.get("error") or body
        return str(message)[:300]
    return str(body)[:300]
