"""rumdl: Markdown."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

import tomli_w

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, expect_report, read_json, settings
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


def _overrides(data: Mapping[str, Any], prefix: str = "") -> Iterator[str]:
    """The settings as ``KEY = VALUE`` snippets, one per leaf."""
    for key, value in data.items():
        if isinstance(value, Mapping):
            yield from _overrides(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{tomli_w.dumps({key: value}, multiline_strings=False).strip()}"


class Rumdl(BaseAdapter):
    cacheable = True
    name = "rumdl"
    languages = frozenset({"markdown"})

    def argv(self, unit: RunUnit) -> list[str]:
        config = settings(unit, self.name)
        argv = ["rumdl", "check", "--no-config", "--no-cache", "--output-format", "json"]
        for snippet in _overrides(config):
            argv += ["--config", " ".join(snippet.split("\n"))]
        return [*argv, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout or "[]")
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["file"], unit)
            if path is None:
                continue
            findings.append(
                Finding(
                    tool=self.name,
                    rule=entry["rule"],
                    path=path,
                    line=entry["line"],
                    message=entry["message"],
                    fixable=bool(entry.get("fixable")),
                )
            )
        return findings
