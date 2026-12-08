"""clang-tidy and clang-format: C and C++."""

from __future__ import annotations

import re

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit
from quality_guard.adapters.common import copy_files, expect_exit, settings, write_yaml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_DIAGNOSTIC = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+):\d+: (?P<level>warning|error): (?P<message>.*?)"
    r"(?: \[(?P<rule>[^\]]+)\])?$",
    re.MULTILINE,
)


class ClangTidy(BaseAdapter):
    name = "clang-tidy"
    languages = frozenset({"c"})
    timeout: float = 600

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        config.pop("level", None)
        config.pop("flags", None)
        write_yaml(unit, "clang-tidy.yml", config)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "clang-tidy",
            f"--config-file={unit.config_dir / 'clang-tidy.yml'}",
            "--quiet",
            *self.file_arguments(unit),
            # Everything after "--" is the compiler command; no compile database is read.
            "--",
            *(settings(unit, self.name).get("flags") or []),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        found: dict[tuple[str, int, str], Finding] = {}
        for match in _DIAGNOSTIC.finditer(result.stdout):
            path = self.relative(match["path"], unit)
            if path is None:
                continue
            rule = (match["rule"] or "diagnostic").split(",")[0]
            found[(path, int(match["line"]), rule)] = Finding(
                self.name, rule, path, int(match["line"]), match["message"]
            )
        if result.exit_code and not found:
            raise AdapterError(f"failed without a finding: {result.stderr.strip()[-300:]}")
        return list(found.values())


class ClangFormat(BaseAdapter):
    name = "clang-format"
    languages = frozenset({"c"})

    def render(self, unit: RunUnit) -> None:
        config = settings(unit, self.name)
        config.pop("level", None)
        write_yaml(unit, "clang-format.yml", config)
        copy_files(unit)

    def argv(self, unit: RunUnit) -> list[str]:
        return [
            "clang-format",
            f"--style=file:{unit.config_dir / 'clang-format.yml'}",
            "--dry-run",
            "--Werror",
            *(
                str(unit.config_dir / "project" / n.removeprefix(unit.part_path))
                for n in unit.files
            ),
        ]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1))
        project = f"{unit.config_dir / 'project'}/"
        paths = {
            f"{unit.part_path}{match['path'].removeprefix(project)}"
            for match in _DIAGNOSTIC.finditer(result.stderr)
            if match["path"].startswith(project)
        }
        if result.exit_code and not paths:
            raise AdapterError(f"failed without a file: {result.stderr.strip()[-300:]}")
        return [
            Finding(self.name, "format", path, 0, "not formatted", fixable=True)
            for path in sorted(paths)
        ]
