"""Young tools that run next to an established one. Their findings never fail the gate."""

from __future__ import annotations

import re

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import (
    copy_files,
    expect_exit,
    expect_report,
    read_json,
    settings,
    strict_level,
    write_json,
    write_yaml,
)
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_PARSABLE = re.compile(
    r"^(?P<path>.*):(?P<line>\d+):\d+: \[(?P<level>error|warning)\] (?P<message>.*?)"
    r"(?: \((?P<rule>[\w-]+)\))?$"
)
_WOULD = re.compile(r"^Would reformat: (?P<path>.+)$", re.MULTILINE)


class Shuck(BaseAdapter):
    name = "shuck"
    languages = frozenset({"shell"})

    @property
    def section(self) -> str:
        return "shellcheck"

    def argv(self, unit: RunUnit) -> list[str]:
        options = ["--isolated", "check", "--no-cache", "--output-format", "json"]
        return ["shuck", *options, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout or "[]")
        expect_report(result, entries)
        for entry in entries:
            path = self.relative(entry["filename"], unit)
            if path is not None:
                findings.append(
                    Finding(
                        self.name,
                        entry["code"],
                        path,
                        entry["location"]["row"],
                        entry["message"],
                        level=strict_level(entry["severity"]),
                    )
                )
        return findings


class Droast(BaseAdapter):
    name = "droast"
    languages = frozenset({"dockerfile"})

    @property
    def section(self) -> str:
        return "hadolint"

    def render(self, unit: RunUnit) -> None:
        (unit.config_dir / "droast.toml").write_text("", encoding="utf-8")

    def argv(self, unit: RunUnit) -> list[str]:
        config = str(unit.config_dir / "droast.toml")
        options = ["--config", config, "--format", "json", "--no-roast", "--no-fail"]
        return ["droast", *options, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0,))
        report = read_json(result.stdout)
        findings = []
        # One file gives an object, several give a list.
        for entry in report if isinstance(report, list) else [report]:
            path = self.relative(entry["file"], unit)
            if path is None:
                continue
            findings += [
                Finding(
                    self.name,
                    item["rule"],
                    path,
                    item["line"],
                    item["message"],
                    level=strict_level(item["severity"].lower()),
                )
                for item in entry["findings"]
            ]
        return findings


class Ryl(BaseAdapter):
    name = "ryl"
    languages = frozenset({"yaml", "github-actions"})

    @property
    def section(self) -> str:
        return "yamllint"

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.section)
        write_yaml(unit, "ryl.yml", config or {"extends": "default"})

    def argv(self, unit: RunUnit) -> list[str]:
        options = ["check", "--no-cache", "--offline", "--no-progress"]
        options += ["-c", str(unit.config_dir / "ryl.yml"), "-f", "parsable", "-o", "-"]
        return ["ryl", *options, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        for line in result.stdout.splitlines():
            if match := _PARSABLE.match(line):
                path = self.relative(match["path"], unit)
                if path is not None:
                    rule = match["rule"] or "syntax"
                    level = strict_level(match["level"])
                    number = int(match["line"])
                    findings.append(
                        Finding(self.name, rule, path, number, match["message"], level=level)
                    )
        if result.exit_code and not findings:
            raise AdapterError(f"failed without a finding: {result.stderr.strip()[-300:]}")
        return findings


class BiomeHtml(BaseAdapter):
    name = "biome-html"
    languages = frozenset({"html"})

    @property
    def section(self) -> str:
        return "html-validate"

    def version_argv(self) -> list[str]:
        return ["biome", "--version"]

    def render(self, unit: RunUnit) -> None:
        config = {"html": {"linter": {"enabled": True}}, "linter": {"rules": {"recommended": True}}}
        write_json(unit, "biome.json", config)

    def argv(self, unit: RunUnit) -> list[str]:
        options = ["lint", f"--config-path={unit.config_dir}", "--vcs-enabled=false"]
        options += ["--max-diagnostics=none", "--reporter=json"]
        return ["biome", *options, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        entries = read_json(result.stdout)["diagnostics"]
        expect_report(result, entries)
        for entry in entries:
            location = entry.get("location") or {}
            path = self.relative(location.get("path", ""), unit)
            if path:
                findings.append(
                    Finding(
                        self.name,
                        entry["category"],
                        path,
                        location.get("start", {}).get("line", 0),
                        entry["message"],
                        level=strict_level(entry["severity"]),
                    )
                )
        return findings


class Djangofmt(BaseAdapter):
    name = "djangofmt"
    languages = frozenset({"jinja"})

    @property
    def section(self) -> str:
        return "djlint-format"

    def render(self, unit: RunUnit) -> None:
        copy_files(unit)

    def argv(self, unit: RunUnit) -> list[str]:
        copies = unit.config_dir / "project"
        files = (str(copies / name.removeprefix(unit.part_path)) for name in unit.files)
        return ["djangofmt", "--profile", "jinja", "--check", *files]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        for match in _WOULD.finditer(result.stderr):
            name = match["path"].strip()
            ending = [n for n in unit.files if name.endswith(n.removeprefix(unit.part_path))]
            if ending:
                path = max(ending, key=len)
                findings.append(
                    Finding(self.name, "format", path, 0, "not formatted", fixable=True)
                )
        if result.exit_code and not findings:
            raise AdapterError(f"failed without a file: {result.stderr.strip()[-300:]}")
        return findings
