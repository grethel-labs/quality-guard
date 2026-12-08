"""hadolint: Dockerfiles."""

from __future__ import annotations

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


class Hadolint(BaseAdapter):
    name = "hadolint"
    languages = frozenset({"dockerfile"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        config.pop("level", None)
        write_yaml(unit, "hadolint.yaml", config)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "hadolint",
            "--config",
            str(unit.config_dir / "hadolint.yaml"),
            "--no-color",
            "--format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        for entry in read_json(result.stdout):
            path = self.relative(entry["file"], unit)
            if path is not None:
                findings.append(
                    Finding(
                        self.name,
                        entry["code"],
                        path,
                        entry["line"],
                        entry["message"],
                        level=strict_level(entry["level"]),
                    )
                )
        return findings
