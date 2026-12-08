"""ShellCheck: shell scripts."""

from __future__ import annotations

import re

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    expect_exit,
    expect_report,
    read_json,
    settings,
    strict_level,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


class Shellcheck(BaseAdapter):
    keys: frozenset[str] | None = frozenset({"enable", "exclude"})
    name = "shellcheck"
    languages = frozenset({"shell"})

    def version_from(self, output: str) -> str:
        match = re.search(r"^version: (\S+)", output, re.MULTILINE)
        return match[1] if match else super().version_from(output)

    def argv(self, unit: RunUnit) -> list[str]:
        config = settings(unit, self.name)
        argv = ["shellcheck", "--norc", "--format", "json1"]
        for option in ("enable", "exclude"):
            if config.get(option):
                argv.append(f"--{option}={','.join(config[option])}")
        return [*argv, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout)["comments"]
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["file"], unit)
            if path is not None:
                findings.append(
                    Finding(
                        self.name,
                        f"SC{entry['code']}",
                        path,
                        entry["line"],
                        entry["message"],
                        level=strict_level(entry["level"]),
                        end_line=entry.get("endLine"),
                        fixable=bool(entry.get("fix")),
                    )
                )
        return findings
