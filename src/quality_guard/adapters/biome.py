"""Biome, used for formatting only: lint is oxlint's job."""

from __future__ import annotations

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    write_json,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


class BiomeFormat(BaseAdapter):
    cacheable = True
    name = "biome-format"
    languages = frozenset({"typescript", "javascript", "css", "json"})

    def version_argv(self) -> list[str]:
        return ["biome", "--version"]

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_json(unit, "biome.json", config)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "biome",
            "format",
            f"--config-path={unit.config_dir}",
            "--vcs-enabled=false",
            "--max-diagnostics=none",
            "--reporter=json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout)["diagnostics"]
        expect_report(result, entries)
        for entry in entries:
            location = entry.get("location") or {}
            path = self.relative(location.get("path", ""), unit)
            if not path:
                if entry.get("severity") == "error":
                    raise AdapterError(str(entry.get("message", ""))[:300])
                continue
            if entry.get("category") == "format":
                findings.append(
                    Finding(self.name, "format", path, 0, "not formatted", fixable=True)
                )
            elif entry.get("severity") == "error":
                line = location.get("start", {}).get("line", 0)
                findings.append(Finding(self.name, "syntax", path, line, entry["message"]))
        return findings
