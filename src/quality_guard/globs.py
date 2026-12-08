"""Path patterns: ``*``, ``**``, ``?``, ``[...]`` and ``{a,b}``."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath

_BRACES = re.compile(r"\{([^{}]*)\}")


def expand(pattern: str) -> Iterator[str]:
    """The patterns without braces that ``pattern`` stands for."""
    found = _BRACES.search(pattern)
    if not found:
        yield pattern
        return
    for choice in found[1].split(","):
        yield from expand(pattern[: found.start()] + choice + pattern[found.end() :])


def matches(path: str, pattern: str) -> bool:
    pure = PurePosixPath(path)
    return any(pure.full_match(one) for one in expand(pattern))
