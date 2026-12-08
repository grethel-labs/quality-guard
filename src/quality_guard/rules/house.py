"""The house standard: one directory of layer files."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class ConfigError(Exception):
    """A rule file or repository file that cannot be used.

    The message reads ``<file>: <entry>: <problem>``.
    """


@dataclass(frozen=True)
class HouseRules:
    root: Path
    house: dict[str, Any]
    kinds: dict[str, dict[str, Any]]
    languages: dict[str, dict[str, Any]]

    def layers(self) -> Iterator[dict[str, Any]]:
        yield self.house
        yield from self.kinds.values()
        yield from self.languages.values()


def read_yaml_map(path: Path, name: str) -> dict[str, Any]:
    """Read a YAML file that has to hold a map; an empty file is an empty map."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        reason = " ".join(str(error).split())
        raise ConfigError(f"{name}: cannot be read: {reason}") from error
    if data is None:
        return {}
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        raise ConfigError(f"{name}: has to be a map of names to settings")
    return data


def _read_layers(root: Path, folder: str) -> dict[str, dict[str, Any]]:
    return {
        path.stem: read_yaml_map(path, f"{folder}/{path.name}")
        for path in sorted((root / folder).glob("*.yaml"))
    }


def load_house(root: Path) -> HouseRules:
    """Load ``house.yaml``, ``kinds/`` and ``languages/`` from a house-rules directory."""
    return HouseRules(
        root=root.resolve(),
        house=read_yaml_map(root / "house.yaml", "house.yaml"),
        kinds=_read_layers(root, "kinds"),
        languages=_read_layers(root, "languages"),
    )
