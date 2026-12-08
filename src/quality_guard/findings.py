"""What a tool found, and an identity for it that survives moving lines."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

Level = Literal["error", "warning", "note"]


@dataclass(frozen=True)
class Finding:
    tool: str
    rule: str
    path: str  # relative to the repository; "" for the repository as a whole
    line: int  # 0 when the finding has no line
    message: str
    level: Level = "error"
    end_line: int | None = None
    fixable: bool = False
    fingerprint: str = ""


def _line_text(finding: Finding, source_lines: Sequence[str]) -> str:
    if 0 < finding.line <= len(source_lines):
        return " ".join(source_lines[finding.line - 1].split())
    return ""


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()


def fingerprint(finding: Finding, source_lines: Sequence[str], occurrence: int) -> str:
    """Identify a finding by tool, rule, file, the text of its line and how often before."""
    return _digest(
        finding.tool,
        finding.rule,
        finding.path,
        _line_text(finding, source_lines),
        str(occurrence),
    )


def with_fingerprints(
    findings: Iterable[Finding], read: Callable[[str], Sequence[str]]
) -> list[Finding]:
    """Return the findings, in their order, each with its fingerprint."""
    result = list(findings)
    seen: Counter[tuple[str, str, str, str]] = Counter()
    for index in sorted(range(len(result)), key=lambda i: (result[i].path, result[i].line)):
        finding = result[index]
        lines = read(finding.path)
        key = (finding.tool, finding.rule, finding.path, _line_text(finding, lines))
        result[index] = replace(finding, fingerprint=fingerprint(finding, lines, seen[key]))
        seen[key] += 1
    return result
