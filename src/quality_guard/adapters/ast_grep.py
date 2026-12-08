"""ast-grep: the house's own patterns, in every language it parses."""

from __future__ import annotations

import shutil

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, read_json_lines, write_yaml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding, Level

_LEVELS: dict[str, Level] = {"error": "error", "warning": "warning"}


class AstGrep(BaseAdapter):
    cacheable = True
    name = "ast-grep"
    languages = frozenset(
        {"python", "typescript", "javascript", "rust", "c", "shell", "html", "css", "yaml"}
    )

    @property
    def section(self) -> str:
        return "patterns"

    def applies(self, unit: RunUnit) -> bool:
        return bool(unit.files and unit.rules.get("patterns"))

    def render(self, unit: RunUnit) -> None:
        folder = unit.config_dir / "rules"
        folder.mkdir()
        root = unit.house_root.resolve()
        for index, name in enumerate(unit.rules["patterns"]):
            source = (root / name).resolve()
            if not source.is_relative_to(root) or not source.is_file():
                raise AdapterError(f"rules: pattern file '{name}' is not in the house rules")
            shutil.copyfile(source, folder / f"{index:04}-{source.name}")
        write_yaml(unit, "sgconfig.yml", {"ruleDirs": ["rules"]})

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "ast-grep",
            "scan",
            "--config",
            str(unit.config_dir / "sgconfig.yml"),
            "--json=stream",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        entries = read_json_lines(result.stdout)
        if result.exit_code == 1 and not entries:
            expect_exit(result, (0,))
        findings = []
        for entry in entries:
            path = self.relative(entry["file"], unit)
            if path is None:
                continue
            findings.append(
                Finding(
                    tool=self.name,
                    rule=entry["ruleId"],
                    path=path,
                    line=entry["range"]["start"]["line"] + 1,
                    end_line=entry["range"]["end"]["line"] + 1,
                    message=entry.get("message") or entry["ruleId"],
                    level=_LEVELS.get(entry.get("severity", ""), "note"),
                    fixable="replacement" in entry,
                )
            )
        return findings
