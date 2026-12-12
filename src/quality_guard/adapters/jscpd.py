"""jscpd: copied blocks, across the whole repository."""

from __future__ import annotations

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import expect_exit, read_json, settings, write_json
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_REPORT = "jscpd-report.json"
_FLAGS = {"min-tokens": "--min-tokens", "min-lines": "--min-lines"}


class Jscpd(BaseAdapter):
    keys: frozenset[str] | None = frozenset({"min-tokens", "min-lines"})
    name = "jscpd"
    scope: Scope = "repo"
    languages = frozenset(
        {"python", "typescript", "javascript", "rust", "c", "shell", "css", "sql", "jinja"}
    )

    def render(self, unit: RunUnit) -> None:
        write_json(unit, "jscpd.json", {})

    def argv(self, unit: RunUnit) -> list[str]:
        argv = [
            "jscpd",
            "--config",
            str(unit.config_dir / "jscpd.json"),
            "--reporters",
            "json",
            "--output",
            str(unit.output_dir),
            "--no-gitignore",
            "--silent",
        ]
        config = settings(unit, self.name)
        for key, flag in _FLAGS.items():
            if key in config:
                argv += [flag, str(int(config[key]))]
        return [*argv, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0,))
        report = unit.output_dir / _REPORT
        if not report.is_file():
            raise AdapterError("wrote no report")
        findings = []
        for clone in read_json(report.read_text(encoding="utf-8"))["duplicates"]:
            pair = (clone["firstFile"], clone["secondFile"])
            for here, there in (pair, pair[::-1]):
                path = self.relative(here["name"], unit)
                other = self.relative(there["name"], unit)
                if path is None or other is None:
                    continue
                findings.append(
                    Finding(
                        tool=self.name,
                        rule="duplicate",
                        path=path,
                        line=here["start"],
                        end_line=here["end"],
                        message=f"{clone['lines']} lines also in {other}:{there['start']}",
                    )
                )
        return findings
