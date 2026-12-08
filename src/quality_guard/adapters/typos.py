"""typos: spelling mistakes in code and text."""

from __future__ import annotations

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json_lines,
    settings,
    write_toml,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "typos.toml"


class Typos(BaseAdapter):
    keys: frozenset[str] | None = frozenset({"extend-words", "extend-identifiers"})
    cacheable = True
    name = "typos"

    def render(self, unit: RunUnit) -> None:
        words = {}
        for key in ("extend-words", "extend-identifiers"):
            value = settings(unit, self.name).get(key)
            if value:
                words[key] = value
        write_toml(unit, _CONFIG, {"default": words})

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "typos",
            "--isolated",
            "--config",
            str(unit.config_dir / _CONFIG),
            "--format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 2))
        findings = []
        entries = read_json_lines(result.stdout)
        expect_report(result, [e for e in entries if e.get("type") in ("typo", "error")])
        for entry in entries:
            if entry.get("type") != "typo":
                if entry.get("type") == "error":
                    raise AdapterError(str(entry.get("msg", entry))[:300])
                continue
            path = self.relative(entry["path"], unit)
            if path is None:
                continue
            corrections = entry.get("corrections") or []
            findings.append(
                Finding(
                    tool=self.name,
                    rule="typo",
                    path=path,
                    line=int(entry.get("line_num", 0)),
                    message=f"'{entry['typo']}' should be {' or '.join(corrections) or 'checked'}",
                    fixable=len(corrections) == 1,
                )
            )
        return findings
