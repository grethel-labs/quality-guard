"""kingfisher: secrets in files. It never calls out to check them."""

from __future__ import annotations

from quality_guard.adapters.base import BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, expect_report, read_first_json
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


class Kingfisher(BaseAdapter):
    keys: frozenset[str] | None = frozenset()
    cacheable = True
    name = "kingfisher"

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "kingfisher",
            "scan",
            "--no-validate",
            "--no-update-check",
            "--redact",
            "--no-dedup",  # otherwise one secret in two files is reported once
            "--format",
            "json",
            *self.file_arguments(unit),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 200, 205))
        findings = []
        entries = read_first_json(result.stdout)["findings"]
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["finding"]["path"], unit)
            if path is None:
                continue
            # Only the rule's own words: nothing the tool took from the file.
            findings.append(
                Finding(
                    tool=self.name,
                    rule=entry["rule"]["id"],
                    path=path,
                    line=entry["finding"]["line"],
                    message=f"looks like a secret ({entry['rule']['name']}); remove and replace it",
                )
            )
        return findings
