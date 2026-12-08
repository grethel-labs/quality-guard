"""html-validate: HTML standard and accessibility."""

from __future__ import annotations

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

_CONFIG = "htmlvalidate.json"


class HtmlValidate(BaseAdapter):
    cacheable = True
    name = "html-validate"
    languages = frozenset({"html"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_json(unit, _CONFIG, {**config, "root": True})

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "html-validate",
            "--config",
            str(unit.config_dir / _CONFIG),
            "--formatter",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout or "[]")
        expect_report(result, sum(len(entry["messages"]) for entry in entries))
        for entry in entries:
            path = self.relative(entry["filePath"], unit)
            if path is None:
                continue
            for message in entry["messages"]:
                findings.append(
                    Finding(
                        self.name,
                        message["ruleId"],
                        path,
                        message["line"],
                        message["message"],
                        level="error" if message["severity"] == 2 else "warning",
                    )
                )
        return findings
