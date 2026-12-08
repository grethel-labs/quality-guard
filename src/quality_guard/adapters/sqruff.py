"""sqruff: SQL."""

from __future__ import annotations

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, expect_report, read_json, settings
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "sqruff.cfg"


def _value(value: object) -> str:
    text = ",".join(map(str, value)) if isinstance(value, list) else str(value)
    if "\n" in text:
        raise AdapterError("rules: a sqruff value cannot span lines")
    return text


class Sqruff(BaseAdapter):
    cacheable = True
    name = "sqruff"
    languages = frozenset({"sql"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        lines = ["[sqruff]", *(f"{key} = {_value(value)}" for key, value in config.items())]
        (unit.config_dir / _CONFIG).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "sqruff",
            "--ignore-local-config",
            "--config",
            str(unit.config_dir / _CONFIG),
            "lint",
            "--disregard-sqruffignores",
            "--quiet",
            "--format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        report = read_json(result.stdout or "{}")
        expect_report(result, sum(len(entries) for entries in report.values()))
        for name, entries in report.items():
            path = self.relative(name, unit)
            if path is None:
                continue
            for entry in entries:
                findings.append(
                    Finding(
                        self.name,
                        entry.get("code") or "syntax",
                        path,
                        entry["range"]["start"]["line"],
                        entry["message"],
                    )
                )
        return findings
