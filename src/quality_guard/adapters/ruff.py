"""ruff: Python lint, and in a second adapter Python formatting."""

from __future__ import annotations

from typing import Any

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    write_toml,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "ruff.toml"
# Settings ruff expects at the top of its file; the others belong to its [lint] table.
_TOP = ("line-length", "target-version", "src", "preview", "indent-width")


class Ruff(BaseAdapter):
    name = "ruff"
    languages = frozenset({"python"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        top: dict[str, Any] = {key: config.pop(key) for key in _TOP if key in config}
        write_toml(unit, _CONFIG, {**top, "lint": config})

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "ruff",
            "check",
            "--config",
            str(unit.config_dir / _CONFIG),
            "--no-cache",
            "--output-format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout)
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["filename"], unit)
            if path is not None:
                findings.append(
                    Finding(
                        self.name,
                        entry["code"] or "syntax",
                        path,
                        entry["location"]["row"],
                        entry["message"],
                        end_line=entry["end_location"]["row"],
                        fixable=(entry.get("fix") or {}).get("applicability") == "safe",
                    )
                )
        return findings


class RuffFormat(BaseAdapter):
    cacheable = True
    name = "ruff-format"
    languages = frozenset({"python"})

    def version_argv(self) -> list[str]:
        return ["ruff", "--version"]

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        top: dict[str, Any] = {key: config.pop(key) for key in _TOP if key in config}
        write_toml(unit, _CONFIG, {**top, "format": config})

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "ruff",
            "format",
            "--check",
            "--config",
            str(unit.config_dir / _CONFIG),
            "--no-cache",
            "--output-format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        paths = set()
        entries = read_json(result.stdout or "[]")
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["filename"], unit)
            if path is not None:
                paths.add(path)
        return [
            Finding(self.name, "format", path, 0, "not formatted", fixable=True)
            for path in sorted(paths)
        ]
