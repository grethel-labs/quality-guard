"""rustfmt: Rust formatting."""

from __future__ import annotations

import re
from pathlib import Path

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, settings, write_toml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "rustfmt.toml"
_ERROR = re.compile(r"^(?P<message>error.*)\n\s*--> (?P<path>.+?):(?P<line>\d+):\d+", re.MULTILINE)


class Rustfmt(BaseAdapter):
    name = "rustfmt"
    languages = frozenset({"rust"})

    def cwd(self, unit: RunUnit) -> Path:
        return unit.config_dir  # so rustup does not follow the repository's toolchain file

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        write_toml(unit, _CONFIG, config)

    def argv(self, unit: RunUnit) -> list[str]:
        config = str(unit.config_dir / _CONFIG)
        files = (str(unit.root / name) for name in unit.files)
        return ["rustfmt", "--check", "-l", "--config-path", config, *files]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        for line in result.stdout.splitlines():
            path = self.relative(line.strip(), unit)
            if path in unit.files:
                findings.append(
                    Finding(self.name, "format", path, 0, "not formatted", fixable=True)
                )
        for match in _ERROR.finditer(result.stderr):
            path = self.relative(match["path"], unit)
            if path is not None:
                findings.append(
                    Finding(self.name, "syntax", path, int(match["line"]), match["message"])
                )
        if result.exit_code and not findings and result.stderr.strip():
            raise AdapterError(f"failed without a file: {result.stderr.strip()[-300:]}")
        return findings
