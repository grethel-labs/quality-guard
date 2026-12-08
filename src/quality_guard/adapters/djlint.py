"""djlint: Jinja templates, once for mistakes and once for formatting."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import copy_files, expect_exit, settings, write_json
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "djlintrc.json"
_LINT = re.compile(r"^(?P<path>.+?)\|(?P<line>\d+):\d+\|(?P<rule>[A-Z]+\d+)\|(?P<message>.*)$")
_RULER = "───"


class _Djlint(BaseAdapter):
    languages = frozenset({"jinja"})

    def version_argv(self) -> list[str]:
        return ["djlint", "--version"]

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        config.pop("level", None)
        write_json(unit, _CONFIG, {"profile": "jinja", **config})
        copy_files(unit)

    def cwd_of_copies(self, unit: RunUnit) -> str:
        return str(unit.config_dir / "project")

    def _argv(self, unit: RunUnit, *options: str) -> list[str]:
        copies = self.cwd_of_copies(unit)
        return [
            "djlint",
            "--configuration",
            str(unit.config_dir / _CONFIG),
            *options,
            *(f"{copies}/{name.removeprefix(unit.part_path)}" for name in unit.files),
        ]

    def _path(self, name: str, unit: RunUnit) -> str | None:
        """The repository path of a name djlint prints for one of the copies.

        djlint shortens a name below the first file's folder to a relative one.
        """
        copies = Path(self.cwd_of_copies(unit))
        first = copies / unit.files[0].removeprefix(unit.part_path)
        full = first.parent / name.strip()  # an absolute name stays as it is
        if not full.is_relative_to(copies):
            return None
        path = f"{unit.part_path}{full.relative_to(copies).as_posix()}"
        return path if path in unit.files else None


class Djlint(_Djlint):
    name = "djlint"

    def argv(self, unit: RunUnit) -> list[str]:
        layout = "{filename}|{line}|{code}|{message}"
        return self._argv(unit, "--lint", "--linter-output-format", layout)

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        findings = []
        for line in result.stdout.splitlines():
            if match := _LINT.match(line):
                path = self._path(match["path"], unit)
                if path is None:
                    raise AdapterError(f"unknown file in output: {match['path']}")
                findings.append(
                    Finding(self.name, match["rule"], path, int(match["line"]), match["message"])
                )
        if result.exit_code and not findings:
            raise AdapterError(f"failed without a finding: {result.stderr.strip()[-300:]}")
        return findings


class DjlintFormat(_Djlint):
    name = "djlint-format"

    def argv(self, unit: RunUnit) -> list[str]:
        return self._argv(unit, "--check")

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        lines = result.stdout.splitlines()
        paths = set()
        for name, below in itertools.pairwise(lines):
            if below.startswith(_RULER):
                path = self._path(name, unit)
                if path is None:
                    raise AdapterError(f"unknown file in output: {name}")
                paths.add(path)
        if result.exit_code and not paths:
            raise AdapterError(f"failed without a file: {result.stderr.strip()[-300:]}")
        return [
            Finding(self.name, "format", path, 0, "not formatted", fixable=True)
            for path in sorted(paths)
        ]
