"""taplo: TOML, once for mistakes and once for formatting."""

from __future__ import annotations

import json
import re

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import expect_exit, settings, write_toml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "taplo.toml"
_LOCATION = re.compile(r"^\s*┌─ (?P<path>.+):(?P<line>\d+):\d+$")
_REPORT = re.compile(r"^(?:\s*)error: (?P<message>.+)$")
_PATH = re.compile(
    r'ERROR taplo:\w+: (?P<message>[^=]*?) (?:error=.*)?path=(?P<path>"(?:[^"\\]|\\.)*")'
)
_NOT_FORMATTED = "the file is not properly formatted"


def _quoted(text: str) -> str:
    try:
        return str(json.loads(text))
    except ValueError:
        return text.strip('"')


class _Taplo(BaseAdapter):
    cacheable = True
    languages = frozenset({"toml"})
    command: tuple[str, ...]

    def version_argv(self) -> list[str]:
        return ["taplo", "--version"]

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "taplo",
            "--colors",
            "never",
            self.command[0],
            "--no-auto-config",
            "--config",
            str(unit.config_dir / _CONFIG),
            *self.command[1:],
            *self.file_arguments(unit),
        ]


class Taplo(_Taplo):
    keys: frozenset[str] | None = frozenset()
    name = "taplo"
    command = ("lint", "--no-schema")

    def render(self, unit: RunUnit) -> None:
        write_toml(unit, _CONFIG, {})

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        message = ""
        for line in result.stderr.splitlines():
            if report := _REPORT.match(line):
                message = report["message"]
            elif location := _LOCATION.match(line):
                path = self.relative(location["path"], unit)
                if path is not None:
                    findings.append(
                        Finding(self.name, "syntax", path, int(location["line"]), message)
                    )
        if result.exit_code and not findings:
            raise AdapterError(f"failed without a location: {result.stderr.strip()[-300:]}")
        return findings


class TaploFormat(_Taplo):
    name = "taplo-format"
    command = ("fmt", "--check")

    def render(self, unit: RunUnit) -> None:
        options = settings(unit, self.name)
        write_toml(unit, _CONFIG, {"formatting": options})

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        for match in _PATH.finditer(result.stderr):
            path = self.relative(_quoted(match["path"]), unit)
            if path is not None and match["message"].strip() == _NOT_FORMATTED:
                findings.append(
                    Finding(self.name, "format", path, 0, "not formatted", fixable=True)
                )
        if result.exit_code and not findings and "syntax" not in result.stderr:
            raise AdapterError(f"failed without a file: {result.stderr.strip()[-300:]}")
        return findings
