"""The structure of the repository itself: required and forbidden files, names, depth."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from quality_guard.findings import Finding
from quality_guard.rules.house import ConfigError

Style = Literal["snake", "kebab", "camel", "pascal", "lower"]

_STYLES: Mapping[str, str] = {
    "snake": r"_*[a-z0-9]+(?:_[a-z0-9]+)*_*",
    "kebab": r"[a-z0-9]+(?:-[a-z0-9]+)*",
    "camel": r"[a-z][a-zA-Z0-9]*",
    "pascal": r"[A-Z][a-zA-Z0-9]*",
    "lower": r"[a-z0-9._-]+",
}


class _Names(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: str
    style: Style | list[Style]


class _Layout(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    enabled: bool = True
    required: list[str] = []
    recommended: list[str] = []
    forbidden: list[str] = []
    names: list[_Names] = []
    max_depth: int | None = Field(None, alias="max-depth")
    level: Literal["error", "warning", "note"] = "error"


def _matches(path: str, pattern: str) -> bool:
    return PurePosixPath(path).full_match(pattern)


def check_layout(files: Sequence[str], rules: Mapping[str, Any]) -> list[Finding]:
    """Findings about the files of the whole repository."""
    try:
        layout = _Layout.model_validate(rules.get("layout") or {})
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(item) for item in first["loc"])
        raise ConfigError(f"rules: layout.{where}: {first['msg']}") from error
    if not layout.enabled:
        return []

    def finding(rule: str, path: str, message: str) -> Finding:
        return Finding("layout", rule, path, 0, message, level=layout.level)

    found = [
        finding("layout/required", pattern, f"the repository has to have {pattern}")
        for pattern in layout.required
        if not any(_matches(name, pattern) for name in files)
    ]
    found += [
        Finding("layout", "layout/recommended", pattern, 0, f"add {pattern}", level="warning")
        for pattern in layout.recommended
        if not any(_matches(name, pattern) for name in files)
    ]
    for name in sorted(files):
        if any(_matches(name, pattern) for pattern in layout.forbidden):
            found.append(finding("layout/forbidden", name, "this file does not belong in Git"))
        stem = PurePosixPath(name).name.split(".")[0]
        for rule in layout.names:
            styles = [rule.style] if isinstance(rule.style, str) else rule.style
            if stem and _matches(name, rule.files):
                if not any(re.fullmatch(_STYLES[style], stem) for style in styles):
                    wanted = " or ".join(styles)
                    found.append(finding("layout/name", name, f"name it in {wanted} case"))
                break  # the first rule that matches a file decides
        if layout.max_depth and len(PurePosixPath(name).parts) > layout.max_depth:
            message = f"nested deeper than {layout.max_depth} levels"
            found.append(finding("layout/depth", name, message))
    return found
