"""fallow: unused TypeScript and JavaScript code, import cycles and layer rules."""

from __future__ import annotations

from dataclasses import replace

from quality_guard.adapters.base import BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    write_json,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding
from quality_guard.sarif import parse_sarif

_CONFIG = "fallowrc.json"


class Fallow(BaseAdapter):
    name = "fallow"
    languages = frozenset({"typescript", "javascript"})
    scope: Scope = "part"

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_json(unit, _CONFIG, config)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "fallow",
            "dead-code",
            "--config",
            str(unit.config_dir / _CONFIG),
            "--format",
            "sarif",
            "--no-cache",
            "--quiet",
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        report = read_json(result.stdout)
        expect_report(result, sum(len(run.get("results", [])) for run in report.get("runs", [])))
        found = parse_sarif(report, self.name, self.cwd(unit))
        # fallow names files relative to the part.
        return [replace(f, path=f"{unit.part_path}{f.path}") if f.path else f for f in found]
