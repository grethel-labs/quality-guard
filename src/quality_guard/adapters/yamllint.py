"""yamllint: YAML files, GitHub workflows included."""

from __future__ import annotations

import re

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, settings, write_yaml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_LINE = re.compile(
    r"^(?P<path>.*):(?P<line>\d+):\d+: \[(?P<level>error|warning)\] (?P<message>.*?)"
    r"(?: \((?P<rule>[\w-]+)\))?$"
)


class Yamllint(BaseAdapter):
    name = "yamllint"
    languages = frozenset({"yaml", "github-actions"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        config.pop("level", None)
        write_yaml(unit, "yamllint.yml", config or {"extends": "default"})

    def argv(self, unit: RunUnit) -> list[str]:
        config = str(unit.config_dir / "yamllint.yml")
        return ["yamllint", "-c", config, "-f", "parsable", *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1, 2))
        findings = []
        for line in result.stdout.splitlines():
            match = _LINE.match(line)
            if not match:
                raise AdapterError(f"unreadable output: {line[:200]}")
            path = self.relative(match["path"], unit)
            if path is None:
                continue
            findings.append(
                Finding(
                    tool=self.name,
                    rule=match["rule"] or "syntax",
                    path=path,
                    line=int(match["line"]),
                    message=match["message"],
                    level="error" if match["level"] == "error" else "warning",
                )
            )
        if result.exit_code and not findings:
            expect_exit(result, (0,))
        return findings
