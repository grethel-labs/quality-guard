"""What the controller holds while it runs: the store, the key, the platforms."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from quality_guard.clock import Clock
from quality_guard.platforms.base import Platform
from quality_guard.platforms.factory import PlatformFactory
from quality_guard.secretbox import SecretBox, new_token, token_hash
from quality_guard.server.store import Repository, Store

ADMIN_FILE = "admin-token"


@dataclass
class Rules:
    """The house rules every run uses: one commit of one repository."""

    connection_id: int
    repository: str
    ref: str
    sha: str
    clone_url: str


@dataclass
class Controller:
    store: Store
    platforms: PlatformFactory
    clock: Clock
    public_url: str
    full_runs_queued: list[str] = field(default_factory=list)

    def close(self) -> None:
        self.store.close()

    def platform_for(self, connection_id: int, full_name: str) -> Platform:
        connection = self.store.connection(connection_id)
        if connection is None:
            raise LookupError(f"no connection {connection_id}")
        return self.platforms(
            connection.kind,
            connection.base_url,
            full_name,
            token=self.store.connection_token(connection_id),
            ca_pem=connection.ca_pem,
        )

    def platform(self, repository: Repository) -> Platform:
        return self.platform_for(repository.connection_id, repository.full_name)

    def rules(self) -> Rules | None:
        stored = self.store.setting("rules")
        return None if stored is None else Rules(**stored)

    def set_rules(self, rules: Rules) -> bool:
        """Stores the rules; True when they name another commit than before."""
        before = self.rules()
        self.store.set_setting("rules", rules.__dict__)
        return before is None or before.sha != rules.sha

    def queue_full_all(self) -> None:
        """New rules: every watched branch needs a new baseline. Replaced by the run logic."""
        for repository in self.store.repositories():
            self.full_runs_queued += [f"{repository.full_name}@{b}" for b in repository.watched]

    def admin_hash(self) -> str:
        return str(self.store.setting("admin_token_hash", ""))


def open_controller(
    data: Path, platforms: PlatformFactory, clock: Clock, public_url: str
) -> Controller:
    """Opens the data directory; the first start makes the key and the admin token."""
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    box = SecretBox.from_file(data / "secret.key")
    controller = Controller(
        Store(data / "quality-guard.sqlite", box, clock), platforms, clock, public_url
    )
    if not controller.admin_hash():
        token = new_token("qga_")
        _write_private(data / ADMIN_FILE, token + "\n")
        controller.store.set_setting("admin_token_hash", token_hash(token))
    return controller


def _write_private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def public(values: dict[str, Any], *hidden: str) -> dict[str, Any]:
    return {key: value for key, value in values.items() if key not in hidden}
