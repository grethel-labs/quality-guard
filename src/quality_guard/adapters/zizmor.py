"""zizmor: security of GitHub workflows, without any call to GitHub."""

from __future__ import annotations

from dataclasses import replace

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    read_json,
    settings,
    strict_level,
    write_yaml,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding
from quality_guard.sarif import parse_sarif


class Zizmor(BaseAdapter):
    keys: frozenset[str] | None = frozenset({"rules"})
    name = "zizmor"
    languages = frozenset({"github-actions"})

    def render(self, unit: RunUnit) -> None:
        rules = settings(unit, self.name).get("rules")
        if rules:
            write_yaml(unit, "zizmor.yml", {"rules": rules})

    def argv(self, unit: RunUnit) -> list[str]:
        config = unit.config_dir / "zizmor.yml"
        chosen = ["--config", str(config)] if config.exists() else ["--no-config"]
        return ["zizmor", "--offline", *chosen, "--format", "sarif", *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0,))
        found = parse_sarif(read_json(result.stdout), self.name, unit.root)
        return [replace(f, level=strict_level(f.level)) for f in found]
