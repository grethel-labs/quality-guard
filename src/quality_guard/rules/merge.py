"""Merging rule layers and applying a repository's overrides. Pure functions."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = _Unset()


class RuleError(ValueError):
    """A rule layer or an override that cannot be applied."""


@dataclass(frozen=True)
class Override:
    """One change a repository makes to the house rules.

    ``path`` is dot-separated. Either ``value`` replaces what is there, or ``add`` and
    ``remove`` change a list.
    """

    path: str
    reason: str
    value: Any = UNSET
    add: tuple[Any, ...] = ()
    remove: tuple[Any, ...] = ()


def merge(base: Mapping[str, Any], layer: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``base`` with ``layer`` on top: maps merge, everything else replaces."""
    result = copy.deepcopy(dict(base))
    for key, value in layer.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            result[key] = merge(current, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def apply_override(rules: Mapping[str, Any], override: Override) -> dict[str, Any]:
    """Return a copy of ``rules`` with the override applied."""
    result = copy.deepcopy(dict(rules))
    *parents, leaf = override.path.split(".")
    node = result
    for depth, key in enumerate(parents):
        child = node.get(key)
        if not isinstance(child, dict):
            missing = ".".join(parents[: depth + 1])
            raise RuleError(f"unknown rule '{override.path}': there is no section '{missing}'")
        node = child
    if override.value is not UNSET:
        node[leaf] = copy.deepcopy(override.value)
        return result
    current = node.get(leaf, [])
    if not isinstance(current, list):
        raise RuleError(f"'{override.path}' is not a list: add and remove need one")
    kept = [item for item in current if item not in override.remove]
    for item in override.add:
        if item not in kept:
            kept.append(copy.deepcopy(item))
    node[leaf] = kept
    return result
