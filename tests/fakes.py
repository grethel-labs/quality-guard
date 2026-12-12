"""Stand-ins for a tool and for running it."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quality_guard.adapters.base import AdapterError, BaseAdapter, RunUnit, Scope
from quality_guard.execute import ProcessResult
from quality_guard.findings import Finding


@dataclass
class FakeAdapter(BaseAdapter):
    """Reports whatever its tool prints as ``path:line:rule`` lines."""

    name: str = "a"
    scope: Scope = "files"
    languages: frozenset[str] = frozenset()
    seen: list[RunUnit] = field(default_factory=list)
    config_dirs: list[Path] = field(default_factory=list)
    cacheable = True

    def applies(self, unit: RunUnit) -> bool:
        return bool(unit.files)

    def render(self, unit: RunUnit) -> None:
        (unit.config_dir / "config").write_text(self.name)
        self.config_dirs.append(unit.config_dir)

    def argv(self, unit: RunUnit) -> list[str]:
        self.seen.append(unit)
        return [self.name, *self.file_arguments(unit)]

    def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]:
        findings = []
        for line in result.stdout.splitlines():
            if line.count(":") != 2:
                raise AdapterError(f"unreadable output: {line}")
            path, number, rule = line.split(":")
            relative = self.relative(path, unit)
            if relative is not None:
                findings.append(Finding(self.name, rule, relative, int(number), "m"))
        return findings

    @property
    def seen_files(self) -> list[tuple[str, ...]]:
        return [unit.files for unit in self.seen]


class FakeExecutor:
    """By default every file that is passed has one finding on line 1."""

    def __init__(
        self,
        delay: float = 0,
        outputs: dict[str, ProcessResult] | None = None,
    ) -> None:
        self.delay = delay
        self.outputs = outputs or {}
        self.calls: list[list[str]] = []

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        if argv[1:] == ["--version"]:
            return self.outputs.get(f"{argv[0]} --version", ProcessResult(0, "1.0\n", ""))
        self.calls.append(list(argv))
        await asyncio.sleep(self.delay)
        if argv[0] in self.outputs:
            return self.outputs[argv[0]]
        return ProcessResult(1, "".join(f"{name}:1:R\n" for name in argv[1:]), "")


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)
