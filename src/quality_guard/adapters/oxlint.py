"""oxlint: JavaScript and TypeScript lint."""

from __future__ import annotations

import re

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    write_json,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "oxlintrc.json"
_CODE = re.compile(r"^(?P<plugin>[\w@/-]+)\((?P<rule>[\w-]+)\)$")


class Oxlint(BaseAdapter):
    name = "oxlint"
    languages = frozenset({"typescript", "javascript"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_json(unit, _CONFIG, config)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "oxlint",
            "--config",
            str(unit.config_dir / _CONFIG),
            "--disable-nested-config",
            "--no-ignore",
            "--format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout)["diagnostics"]
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["filename"], unit)
            if path is None:
                continue
            code = entry.get("code") or "syntax"
            match = _CODE.match(code)
            labels = entry.get("labels") or [{}]
            findings.append(
                Finding(
                    self.name,
                    f"{match['plugin']}/{match['rule']}" if match else code,
                    path,
                    labels[0].get("span", {}).get("line", 0),
                    entry["message"],
                    level="error" if entry.get("severity") == "error" else "warning",
                )
            )
        return findings
