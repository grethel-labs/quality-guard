"""clippy: Rust lint. It builds the project, so it runs code of the repository."""

from __future__ import annotations

import re
from pathlib import Path

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.adapters.common import expect_exit, read_json_lines, settings, write_toml
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

_FLAGS = {"allow": "-A", "warn": "-W", "deny": "-D"}


class Clippy(BaseAdapter):
    keys: frozenset[str] | None = frozenset({"allow", "warn", "deny", "config"})
    name = "clippy"
    languages = frozenset({"rust"})
    scope: Scope = "part"
    required = True
    runs_code = True  # build scripts and procedural macros are compiled and run
    timeout: float = 1800

    def cwd(self, unit: RunUnit) -> Path:
        # cargo and rustup read .cargo/config.toml and rust-toolchain.toml from the folder
        # they start in and its parents; the repository's own must have no effect.
        return unit.config_dir

    def _crate(self, unit: RunUnit) -> Path:
        return unit.root / unit.part_path

    def version_argv(self) -> list[str]:
        return ["cargo", "clippy", "--version"]

    def skip_reason(self, unit: RunUnit) -> str | None:
        folder = self._crate(unit)
        if not (folder / "Cargo.toml").is_file():
            return "no Cargo.toml in this part"
        locked = any((place / "Cargo.lock").is_file() for place in (folder, unit.root))
        return None if locked else "no Cargo.lock; commit it to have clippy run"

    def render(self, unit: RunUnit) -> None:
        write_toml(unit, "clippy.toml", settings(unit, self.name).get("config") or {})

    def argv(self, unit: RunUnit) -> list[str]:
        config = settings(unit, self.name)
        argv = [
            "env",
            f"CLIPPY_CONF_DIR={unit.config_dir}",
            "cargo",
            "clippy",
            "--all-targets",
            "--manifest-path",
            str(self._crate(unit) / "Cargo.toml"),
            "--locked",
            "--offline",
            "--target-dir",
            str(unit.output_dir / "target"),
            "--message-format=json",
            "--quiet",
            "--",
        ]
        for key, flag in _FLAGS.items():
            for lint in config.get(key) or []:
                argv += [flag, lint]
        return argv

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        expect_exit(result, (0, 101))
        found: dict[tuple[str, str, int, str], Finding] = {}
        for entry in read_json_lines(result.stdout):
            if entry.get("reason") != "compiler-message":
                continue
            message = entry["message"]
            span = next((s for s in message["spans"] if s["is_primary"]), None)
            if span is None or message["level"] not in ("warning", "error"):
                continue
            path = self._path(span["file_name"], unit)
            if path is None:
                continue
            rule = (message.get("code") or {}).get("code") or "compile"
            fixable = any(
                s.get("suggestion_applicability") == "MachineApplicable"
                for child in message.get("children", [])
                for s in child.get("spans", [])
            )
            key = (rule, path, span["line_start"], message["message"])
            found[key] = Finding(
                self.name,
                rule,
                path,
                span["line_start"],
                message["message"],
                end_line=span["line_end"],
                fixable=fixable,
            )
        if result.exit_code and not found:
            tail = re.sub(r"\s+", " ", result.stderr.strip())[-300:]
            raise AdapterError(f"the project did not build: {tail}")
        return list(found.values())

    def _path(self, name: str, unit: RunUnit) -> str | None:
        """Cargo names files relative to its workspace: the part, or the repository."""
        for base in (self._crate(unit), unit.root):
            if (base / name).is_file():
                return self.relative(str((Path(base) / name).resolve()), unit)
        return None
