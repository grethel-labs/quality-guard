"""Builds the platform client for one repository. From repo-guard 568ca0f, token only."""

from __future__ import annotations

from typing import Protocol

import httpx

from quality_guard.platforms.base import Platform, PlatformKind
from quality_guard.platforms.forgejo import Forgejo
from quality_guard.platforms.github import GitHub
from quality_guard.platforms.gitlab import GitLab


class PlatformFactory(Protocol):
    def __call__(
        self,
        kind: str,
        base_url: str,
        full_name: str,
        *,
        token: str,
        ca_pem: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Platform: ...


def build_platform(
    kind: str,
    base_url: str,
    full_name: str,
    *,
    token: str,
    ca_pem: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
) -> Platform:
    try:
        known = PlatformKind(kind)
    except ValueError as error:
        raise ValueError(f"not a platform quality-guard knows: {kind}") from error
    if known is PlatformKind.GITHUB:
        return GitHub(base_url, full_name, token=token, ca_pem=ca_pem, transport=transport)
    if known is PlatformKind.GITLAB:
        return GitLab(base_url, full_name, token=token, ca_pem=ca_pem, transport=transport)
    return Forgejo(base_url, full_name, token=token, kind=known, ca_pem=ca_pem, transport=transport)
