"""Comments that switch a tool off are findings of their own."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

from quality_guard.findings import Finding


@dataclass(frozen=True)
class _Marker:
    tool: str
    pattern: re.Pattern[str]  # a group named ``codes``, if present, lists what is switched off


def _marker(tool: str, pattern: str) -> _Marker:
    return _Marker(tool, re.compile(pattern))


_CODES = r"(?P<codes>[A-Za-z][\w/-]*(?:\s*,\s*[A-Za-z][\w/-]*)*)"

_SCRIPT = (
    _marker("oxlint", r"(?:oxlint|eslint)-disable(?:-next-line|-line)?"),
    _marker("biome", r"biome-ignore"),
    _marker("biome-format", r"prettier-ignore"),
    _marker("fallow", r"fallow-ignore"),
)
_ACTIONS = (
    _marker("yamllint", r"#\s*yamllint disable"),
    _marker("zizmor", r"#\s*zizmor:\s*ignore(?:\[" + _CODES + r"\])?"),
)

_MARKERS: dict[str, tuple[_Marker, ...]] = {
    "python": (
        _marker("ruff", r"#\s*(?:ruff:\s*)?noqa(?::\s*" + _CODES + r")?"),
        _marker("ty", r"#\s*(?:type|ty):\s*ignore(?:\[" + _CODES + r"\])?"),
        _marker("ruff-format", r"#\s*(?:fmt|yapf):\s*(?:off|skip|disable)"),
    ),
    "typescript": (*_SCRIPT, _marker("tsc", r"@ts-(?:ignore|expect-error|nocheck)")),
    "javascript": (*_SCRIPT, _marker("tsc", r"@ts-(?:ignore|expect-error|nocheck)")),
    "css": (_marker("biome", r"biome-ignore"), _marker("biome-format", r"prettier-ignore")),
    "json": (_marker("biome", r"biome-ignore"),),
    "rust": (
        _marker("clippy", r"#!?\[\s*(?:allow|expect)\(\s*(?P<codes>[\w:]+(?:\s*,\s*[\w:]+)*)?"),
        _marker("rustfmt", r"rustfmt::skip"),
    ),
    "c": (
        _marker("clang-tidy", r"NOLINT(?:NEXTLINE|BEGIN)?(?:\(" + _CODES + r"\))?"),
        _marker("clang-format", r"clang-format\s+off"),
    ),
    "shell": (_marker("shellcheck", r"#\s*shellcheck\s+disable=" + _CODES),),
    "dockerfile": (_marker("hadolint", r"#\s*hadolint\s+(?:global\s+)?ignore=" + _CODES),),
    "markdown": (_marker("rumdl", r"<!--\s*(?:rumdl|markdownlint)-disable"),),
    "jinja": (_marker("djlint", r"djlint:\s*off"),),
    "html": (
        _marker("html-validate", r"html-validate-disable"),
        _marker("djlint", r"djlint:\s*off"),
    ),
    "sql": (_marker("sqruff", r"--\s*(?:noqa|sqlfluff:)"),),
    "yaml": _ACTIONS,
    "github-actions": _ACTIONS,
}

_ANY_LANGUAGE = (
    _marker("typos", r"typos:\s*ignore"),
    _marker("kingfisher", r"kingfisher:\s*ignore"),
    _marker("ast-grep", r"ast-grep-ignore"),
)


def find_suppressions(
    path: str, text: str, language: str, allowed: Collection[str]
) -> list[Finding]:
    """Report every suppression that the rules do not allow.

    ``allowed`` holds entries like ``ruff:E501`` or ``shellcheck:*``.
    """
    markers = _MARKERS.get(language, ()) + _ANY_LANGUAGE
    findings = []
    for number, line in enumerate(text.splitlines(), start=1):
        for marker in markers:
            match = marker.pattern.search(line)
            if not match or _is_allowed(marker.tool, match, allowed):
                continue
            findings.append(
                Finding(
                    tool="house",
                    rule="house/suppression",
                    path=path,
                    line=number,
                    message=f"switches off a {marker.tool} check; fix the cause instead",
                )
            )
    return findings


def _is_allowed(tool: str, match: re.Match[str], allowed: Collection[str]) -> bool:
    if f"{tool}:*" in allowed:
        return True
    codes = match.groupdict().get("codes")
    if not codes:
        return False
    return all(f"{tool}:{code.strip()}" in allowed for code in codes.split(","))
