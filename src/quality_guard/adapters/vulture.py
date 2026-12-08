"""vulture: Python code that nothing uses."""

from __future__ import annotations

import re

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import expect_exit, expect_report, settings, write_toml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "vulture.toml"
_LINE = re.compile(
    r"^(?P<path>.*?):(?P<line>\d+): (?P<message>(?P<kind>unused \w+|unreachable code)\b.*)$"
)


class Vulture(BaseAdapter):
    name = "vulture"
    languages = frozenset({"python"})
    scope: Scope = "part"

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        options = {key.replace("-", "_"): value for key, value in config.items()}
        write_toml(unit, _CONFIG, {"tool": {"vulture": options}})

    def argv(self, unit: RunUnit) -> list[str]:
        return ["vulture", "--config", str(unit.config_dir / _CONFIG), *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 3))
        findings = []
        expect_report(result, result.stdout.split())
        for line in result.stdout.splitlines():
            match = _LINE.match(line)
            if not match:
                raise AdapterError(f"unreadable output: {line[:200]}")
            path = self.relative(match["path"], unit)
            if path is not None:
                rule = match["kind"].replace(" ", "-")
                findings.append(
                    Finding(self.name, rule, path, int(match["line"]), match["message"])
                )
        return findings
