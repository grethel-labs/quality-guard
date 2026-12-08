"""Helpers that several adapters use: writing configurations and reading output."""

from __future__ import annotations

import json
import shutil
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

import tomli_w
import yaml

from quality_guard.adapters.base import AdapterError, RunUnit
from quality_guard.execute import ProcessResult
from quality_guard.findings import Level


def settings(unit: RunUnit, section: str) -> dict[str, Any]:
    """What the rules say for one tool, without the keys quality-guard reads itself."""
    value = unit.rules.get(section) or {}
    if not isinstance(value, Mapping):
        raise AdapterError(f"rules: {section} has to be a map")
    ours = ("enabled", "level", "warn-rules")
    return {key: item for key, item in value.items() if key not in ours}


def write_toml(unit: RunUnit, name: str, data: Mapping[str, Any]) -> Path:
    path = unit.config_dir / name
    path.write_text(tomli_w.dumps(dict(data)), encoding="utf-8")
    return path


def write_yaml(unit: RunUnit, name: str, data: Any) -> Path:
    path = unit.config_dir / name
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def write_json(unit: RunUnit, name: str, data: Any) -> Path:
    path = unit.config_dir / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def expect_exit(result: ProcessResult, ok: Collection[int]) -> None:
    """Raise unless the exit code is one that means the tool did its work."""
    if result.exit_code not in ok:
        said = (result.stderr.strip() or result.stdout.strip()).split("\n")[:3]
        raise AdapterError(f"exit {result.exit_code}: {' / '.join(said)[:500]}")


def expect_report(result: ProcessResult, entries: Collection[object] | int) -> None:
    """Raise if the tool says it failed or found something but its report is empty.

    ``entries`` is what the report holds, before findings are filtered by file: a crash
    often ends with the same exit code as "found something" and prints nothing.
    """
    count = entries if isinstance(entries, int) else len(entries)
    if result.exit_code and not count:
        said = result.stderr.strip()[-300:]
        raise AdapterError(f"exit {result.exit_code} without a finding: {said}")


def read_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as error:
        raise AdapterError(f"unreadable output: {text.strip()[:200]!r}") from error


def read_first_json(text: str) -> Any:
    """The first JSON value, for tools that print a summary after their report."""
    try:
        return json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError as error:
        raise AdapterError(f"unreadable output: {text.strip()[:200]!r}") from error


def read_json_lines(text: str) -> list[Any]:
    return [read_json(line) for line in text.splitlines() if line.strip()]


def strict_level(level: str) -> Level:
    """A tool's own severity: error and warning fail the gate, anything weaker warns."""
    return "error" if level in ("error", "warning") else "warning"


def copy_files(unit: RunUnit) -> Path:
    """The unit's files in a fresh folder, for tools that would read files next to them."""
    project = unit.config_dir / "project"
    project.mkdir()
    for name in unit.files:
        target = project / name.removeprefix(unit.part_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(unit.root / name, target)
    return project
