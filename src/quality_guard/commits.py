"""Commit and pull request titles that follow Conventional Commits."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from quality_guard.findings import Finding

# Titles Git writes itself; they name another title and need no type of their own.
_GENERATED = ("Merge ", 'Revert "')


def check_titles(titles: Sequence[str], rules: Mapping[str, Any]) -> list[Finding]:
    """One finding per title without an allowed type. No ``types`` rule: no check."""
    types = rules.get("house", {}).get("commit-titles", {}).get("types")
    if not types:
        return []
    allowed = "|".join(re.escape(str(name)) for name in types)
    shape = re.compile(rf"(?:{allowed})(?:\([^()\s][^()]*\))?!?: \S")
    listed = ", ".join(str(name) for name in types)
    return [
        Finding(
            "house",
            "house/commit-title",
            "",
            0,
            f"{title!r} is not a conventional commit title: "
            f"<type>[(scope)][!]: <text>, type one of {listed}",
        )
        for title in titles
        if not title.startswith(_GENERATED) and not shape.match(title)
    ]
