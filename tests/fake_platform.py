"""A platform that answers from memory and records the statuses it was given."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from quality_guard.platforms.base import (
    Credential,
    PlatformError,
    PlatformKind,
    PrState,
    PullRequest,
    RepositoryInfo,
    StatusState,
)


@dataclass
class FakePlatform:
    full_name: str = "acme/app"
    default_branch: str = "main"
    refs: dict[str, str] = field(default_factory=dict)
    pulls: dict[int, PullRequest] = field(default_factory=dict)
    statuses: list[tuple[str, str, str, str, str]] = field(default_factory=list)
    fail_statuses: int = 0
    token: str = "platform-token"
    kind: PlatformKind = PlatformKind.FORGEJO

    async def repository(self) -> RepositoryInfo:
        return RepositoryInfo(
            self.full_name,
            self.default_branch,
            f"https://git.example/{self.full_name}.git",
            f"https://git.example/{self.full_name}",
        )

    async def resolve(self, ref: str) -> str:
        if ref not in self.refs:
            raise PlatformError(404, f"commit does not exist: {ref}")
        return self.refs[ref]

    async def pull_request(self, number: int) -> PullRequest:
        return self.pulls[number]

    def head_ref(self, number: int) -> str:
        return f"refs/pull/{number}/head"

    async def set_status(
        self, sha: str, context: str, state: StatusState, description: str, url: str
    ) -> None:
        if self.fail_statuses:
            self.fail_statuses -= 1
            raise PlatformError(502, "the platform is down")
        self.statuses.append((sha, context, state, description, url))

    async def credential(self) -> Credential:
        return Credential("quality-guard", self.token)

    async def aclose(self) -> None:
        return None


@dataclass
class FakePlatforms:
    """A ``PlatformFactory``: one fake per repository name."""

    by_name: dict[str, FakePlatform] = field(default_factory=dict)
    built: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, kind: str, base_url: str, full_name: str, **options: Any) -> FakePlatform:
        self.built.append({"kind": kind, "base_url": base_url, "full_name": full_name, **options})
        return self.by_name.setdefault(full_name, FakePlatform(full_name))


def pull(number: int, head: str, base_sha: str = "b" * 40, title: str = "feat: x") -> PullRequest:
    return PullRequest(number, title, "u", "topic", "main", head, base_sha, PrState.OPEN)
