"""actionlint: whether GitHub workflows are correct. Shell steps are left to ShellCheck."""

from __future__ import annotations

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    write_yaml,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


class Actionlint(BaseAdapter):
    name = "actionlint"
    languages = frozenset({"github-actions"})

    def version_argv(self) -> list[str]:
        return ["actionlint", "-version"]

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_yaml(unit, "actionlint.yaml", config)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "actionlint",
            "-config-file",
            str(unit.config_dir / "actionlint.yaml"),
            "-shellcheck=",
            "-pyflakes=",
            "-format",
            "{{json .}}",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout) or []
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["filepath"], unit)
            if path is not None:
                findings.append(
                    Finding(self.name, entry["kind"], path, entry["line"], entry["message"])
                )
        return findings
