"""tsc: TypeScript types, one part at a time."""

from __future__ import annotations

import json
import re
from pathlib import Path

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import expect_exit, settings, write_json
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_CONFIG = "tsconfig.json"
_AT_FILE = re.compile(
    r"^(?P<path>.+?)\((?P<line>\d+),\d+\): "
    r"(?P<level>error|warning) (?P<rule>TS\d+): (?P<message>.*)$"
)
_GLOBAL = re.compile(r"^(?P<level>error|warning) (?P<rule>TS\d+): (?P<message>.*)$")


class Tsc(BaseAdapter):
    keys: frozenset[str] | None = frozenset({"compilerOptions"})
    name = "tsc"
    languages = frozenset({"typescript"})
    scope: Scope = "part"
    timeout: float = 600

    def _packages(self, unit: RunUnit) -> list[Path]:
        """The folders with a package.json that the unit's files belong to."""
        found: dict[Path, None] = {}
        for name in unit.files:
            for folder in (unit.root / name).parents:
                if (folder / "package.json").is_file():
                    found[folder] = None
                    break
                if folder == unit.root:
                    break
        return list(found)

    def skip_reason(self, unit: RunUnit) -> str | None:
        for folder in self._packages(unit):
            try:
                package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
                needs = package.get("dependencies") or package.get("devDependencies")
            except (OSError, ValueError, AttributeError):
                continue
            installed = (folder / "node_modules").is_dir() or (unit.root / "node_modules").is_dir()
            if needs and not installed:
                name = folder.relative_to(unit.root).as_posix()
                where = "the repository" if name == "." else f"{name}/"
                return f"dependencies of {where} are not installed"
        return None

    def render(self, unit: RunUnit) -> None:
        options = dict(settings(unit, self.name).get("compilerOptions") or {})
        options["noEmit"] = True
        files = [str(unit.root / name) for name in unit.files]
        write_json(unit, _CONFIG, {"compilerOptions": options, "files": files})
        # "types" are looked up from the configuration file, which is outside the checkout.
        for folder in [*self._packages(unit), unit.root]:
            if (folder / "node_modules").is_dir():
                (unit.config_dir / "node_modules").symlink_to(folder / "node_modules")
                break

    def argv(self, unit: RunUnit) -> list[str]:
        return ["tsc", "--project", str(unit.config_dir / _CONFIG), "--pretty", "false"]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 1, 2))
        findings = []
        for line in result.stdout.splitlines():
            match = _AT_FILE.match(line) or _GLOBAL.match(line)
            if not match:
                continue  # further lines of the message above
            groups = match.groupdict()
            path = self.relative(groups["path"], unit) if "path" in groups else ""
            if path is None:
                continue
            findings.append(
                Finding(
                    self.name,
                    groups["rule"],
                    path,
                    int(groups.get("line") or 0),
                    groups["message"],
                    level="error" if groups["level"] == "error" else "warning",
                )
            )
        if result.exit_code and not findings:
            raise AdapterError(f"failed without a finding: {result.stdout.strip()[-300:]}")
        return findings
