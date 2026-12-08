"""ty: Python types, one part at a time."""

from __future__ import annotations

from quality_guard.adapters.base import BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    write_toml,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "ty.toml"


class Ty(BaseAdapter):
    name = "ty"
    languages = frozenset({"python"})
    scope: Scope = "part"
    timeout: float = 600

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_toml(unit, _CONFIG, config)

    def argv(self, unit: RunUnit) -> list[str]:
        argv = [
            "ty",
            "check",
            "--config-file",
            str(unit.config_dir / _CONFIG),
            "--output-format",
            "gitlab",
            "--no-progress",
        ]
        for folder in (self.cwd(unit), unit.root):
            if (folder / ".venv").is_dir():
                argv += ["--python", str(folder / ".venv")]
                break
        return [*argv, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout or "[]")
        expect_report(result, entries)
        for entry in entries:
            location = entry["location"]
            path = self.relative(location["path"], unit)
            if path is not None:
                rule = entry["check_name"]
                findings.append(
                    Finding(
                        self.name,
                        rule,
                        path,
                        location["positions"]["begin"]["line"],
                        entry["description"].removeprefix(f"{rule}: "),
                        level="warning" if entry["severity"] in ("minor", "info") else "error",
                    )
                )
        return findings
