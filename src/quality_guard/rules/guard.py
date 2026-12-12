"""What a repository's overrides may not do.

Every rule can be overridden. Settings that make a tool load code from a path are not
rules: a repository could use them to run its own code on the machine that scans it.
Only the house rules may set them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from quality_guard.rules.house import ConfigError

_COMPILER_FLAG = re.compile(r"-(?:std=|D|U|I)[^=\s-][\w./=+-]*")


def _never(value: object) -> bool:
    return False


def _each(allowed: Callable[[str], bool]) -> Callable[[object], bool]:
    def check(value: object) -> bool:
        values = value if isinstance(value, list) else [value]
        return all(isinstance(item, str) and allowed(item) for item in values)

    return check


_FLAGS = _each(lambda flag: bool(_COMPILER_FLAG.fullmatch(flag)))

# section -> key, wherever it appears in the section -> which values a repository may set
_GUARDED: Mapping[str, Mapping[str, Callable[[object], bool]]] = {
    "oxlint": {"jsPlugins": _never, "extends": _never},
    "html-validate": {
        "plugins": _never,
        "transform": _never,
        "extends": _each(lambda name: name.startswith("html-validate:")),
        "elements": _each(lambda name: name == "html5"),
    },
    "clang-tidy": {"flags": _FLAGS, "ExtraArgs": _FLAGS, "ExtraArgsBefore": _FLAGS},
    "sqruff": {"templater": _never, "library_path": _never},
}

# The settings quality-guard reads from the "house" section.
_HOUSE = (
    "gate",
    "suppressions",
    "suppressions.allow",
    "commit-titles",
    "commit-titles.types",
)


def _find(value: object, key: str) -> Iterator[Any]:
    if isinstance(value, Mapping):
        for name, item in value.items():
            if name == key:
                yield item
            else:
                yield from _find(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from _find(item, key)


def _paths(value: object, prefix: str = "") -> Iterator[str]:
    if isinstance(value, Mapping):
        for name, item in value.items():
            yield f"{prefix}{name}"
            yield from _paths(item, f"{prefix}{name}.")


def check_overridden(house: Mapping[str, Any], result: Mapping[str, Any], where: str) -> None:
    """Compare the rules before and after the overrides of a repository."""
    for section, keys in _GUARDED.items():
        for key, allowed in keys.items():
            before = list(_find(house.get(section), key))
            for value in _find(result.get(section), key):
                if value not in before and not allowed(value):
                    raise ConfigError(
                        f"{where}: {section}.{key}: only the house rules may set this"
                    )
    known = {*_HOUSE, *_paths(house.get("house"))}
    for path in _paths(result.get("house")):
        if path not in known:
            raise ConfigError(f"{where}: house.{path}: there is no setting of this name")
