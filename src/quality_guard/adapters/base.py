"""What every tool adapter provides."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding

# files: gets the files to look at, batch by batch, and may be cached per file.
# part:  looks at one part of the repository as a whole.
# repo:  looks at the whole repository once.
Scope = Literal["files", "part", "repo"]


class AdapterError(Exception):
    """The tool failed, or printed something the adapter cannot read."""


@dataclass(frozen=True)
class RunUnit:
    root: Path  # the checkout
    part_path: str  # "" or a folder ending in "/"
    files: tuple[str, ...]  # relative to the checkout
    rules: Mapping[str, Any]
    config_dir: Path  # outside the checkout; the adapter renders into it
    house_root: Path
    # outside the checkout; the only folder a tool may write (reports, build output)
    output_dir: Path = Path(os.devnull)


class Adapter(Protocol):
    name: str
    languages: frozenset[str]  # empty: every file
    scope: Scope
    timeout: float
    cacheable: bool  # a file's findings depend on that file and the rules only
    required: bool  # not being able to run is a finding, not just a note
    keys: frozenset[str] | None  # the settings the adapter passes on; None: all of them
    runs_code: bool  # builds or imports repository code: it gets a sandbox of its own

    def version_argv(self) -> list[str]: ...
    def version_from(self, output: str) -> str: ...
    def applies(self, unit: RunUnit) -> bool: ...
    def skip_reason(self, unit: RunUnit) -> str | None: ...
    def cwd(self, unit: RunUnit) -> Path: ...
    def render(self, unit: RunUnit) -> None: ...
    def argv(self, unit: RunUnit) -> list[str]: ...
    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]: ...


class BaseAdapter:
    """Defaults. A concrete adapter overrides ``argv``, ``parse`` and mostly ``render``."""

    name: str = ""
    languages: frozenset[str] = frozenset()
    scope: Scope = "files"
    timeout: float = 300
    cacheable: bool = False
    required: bool = False
    keys: frozenset[str] | None = None
    runs_code: bool = False

    @property
    def section(self) -> str:
        """The key of the rules that configures this tool."""
        return self.name

    def version_argv(self) -> list[str]:
        return [self.name, "--version"]

    def version_from(self, output: str) -> str:
        """The version in what ``version_argv`` printed."""
        return output.strip().split("\n", 1)[0][:100]

    def applies(self, unit: RunUnit) -> bool:
        section = unit.rules.get(self.section)
        if section is None or not unit.files:
            return False
        return not (isinstance(section, Mapping) and section.get("enabled") is False)

    def skip_reason(self, unit: RunUnit) -> str | None:
        """Why the tool applies but cannot run, if so."""
        return None

    def cwd(self, unit: RunUnit) -> Path:
        return unit.root / unit.part_path if self.scope == "part" else unit.root

    def render(self, unit: RunUnit) -> None:
        return None

    def argv(self, unit: RunUnit) -> list[str]:
        raise NotImplementedError

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        raise NotImplementedError

    def file_arguments(self, unit: RunUnit) -> list[str]:
        """The files as arguments, as seen from the folder the tool runs in.

        ``./`` keeps a name from being read as an option.
        """
        prefix = unit.part_path if self.scope == "part" else ""
        return [f"./{name.removeprefix(prefix)}" for name in unit.files]

    def relative(self, path: str, unit: RunUnit) -> str | None:
        """A path a tool printed, relative to the checkout; ``None`` if outside it."""
        root = unit.root.resolve()
        target = (self.cwd(unit) / path).resolve()
        if not target.is_relative_to(root):
            return None
        return "" if target == root else target.relative_to(root).as_posix()
