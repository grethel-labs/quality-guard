"""tach: which Python module may import which.

tach reads ``tach.toml`` from its project folder and has no option for another file, so
the part's Python files are copied next to the rendered file and checked there.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import expect_exit, read_json, settings, write_toml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


def _kebab(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


class Tach(BaseAdapter):
    name = "tach"
    languages = frozenset({"python"})
    scope: Scope = "part"

    def applies(self, unit: RunUnit) -> bool:
        return super().applies(unit) and bool(settings(unit, self.name).get("modules"))

    def cwd(self, unit: RunUnit) -> Path:
        return unit.config_dir / "project"

    def render(self, unit: RunUnit) -> None:
        project = self.cwd(unit)
        for name in unit.files:
            target = project / name.removeprefix(unit.part_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(unit.root / name, target)
        config = settings(unit, self.name)
        config.pop("level", None)
        project.mkdir(exist_ok=True)
        (project / "tach.toml").write_text(
            write_toml(unit, "tach.toml", config).read_text(encoding="utf-8"), encoding="utf-8"
        )

    def argv(self, unit: RunUnit) -> list[str]:
        return ["tach", "check", "--output", "json"]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        entries = read_json(result.stdout or "[]")
        if result.exit_code and not entries:
            raise AdapterError(f"failed without a finding: {result.stderr.strip()[-300:]}")
        findings = []
        for entry in entries:
            located: dict[str, Any] = entry.get("Located") or entry.get("Global") or {}
            details = located.get("details", {})
            code = details.get("Code", details)
            kind, data = next(iter(code.items())) if isinstance(code, dict) else (str(code), {})
            path = located.get("file_path", "")
            words = (
                ", ".join(f"{k}: {v}" for k, v in data.items()) if isinstance(data, dict) else data
            )
            findings.append(
                Finding(
                    self.name,
                    _kebab(kind),
                    f"{unit.part_path}{path}" if path else "",
                    located.get("line_number", 0),
                    str(words),
                    level="error" if located.get("severity", "Error") == "Error" else "warning",
                )
            )
        return findings
