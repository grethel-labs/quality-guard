"""Run every tool that applies to a checkout and collect what they found."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from quality_guard import __version__
from quality_guard.adapters.base import Adapter, AdapterError, RunUnit
from quality_guard.adapters.registry import ADAPTERS, TRIALS
from quality_guard.cache import ResultCache, cache_key
from quality_guard.commits import check_titles
from quality_guard.detect import (
    PartFiles,
    assign_parts,
    language_of,
    part_languages,
    read_head,
    sort_files,
    split_files,
)
from quality_guard.execute import Executor, ProcessResult
from quality_guard.findings import Finding, with_fingerprints
from quality_guard.layout import check_layout
from quality_guard.rules.effective import effective_rules
from quality_guard.rules.house import HouseRules
from quality_guard.rules.repofile import (
    REPO_FILE,
    Exclusion,
    OverrideEntry,
    RepoFile,
    load_repo_file,
)
from quality_guard.suppressions import find_suppressions

BATCH = 500

Isolated = Callable[[], AbstractAsyncContextManager[Executor]]


class Mode(StrEnum):
    FULL = "full"
    CHECK = "check"


class ScanError(Exception):
    """At least one tool did not do its job, so the result cannot be called clean."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ScanResult:
    findings: tuple[Finding, ...]
    trial_findings: tuple[Finding, ...]
    overrides: tuple[OverrideEntry, ...]
    suggested_parts: tuple[PartFiles, ...]
    tools: Mapping[str, str]  # tool -> version
    notes: tuple[str, ...]  # tools that were left out, and why
    seconds: float
    excluded: tuple[Exclusion, ...] = ()


@dataclass(frozen=True)
class _Unit:
    """A unit before it has a configuration folder."""

    part_path: str
    files: tuple[str, ...]
    rules: Mapping[str, Any]


@dataclass
class _Repository:
    root: Path
    house: HouseRules
    repo: RepoFile | None
    parts: list[PartFiles]
    languages: dict[str, str]
    changed: frozenset[str] | None
    unreadable: list[str] = field(default_factory=list)
    tracked: list[str] = field(default_factory=list)
    house_hash: str = field(default="")

    def rules(self, kind: str, *languages: str) -> dict[str, Any]:
        return effective_rules(self.house, self.repo, kind, *languages)

    def units(self, adapter: Adapter) -> list[_Unit]:
        if adapter.scope == "repo":
            return self._repository_units(adapter)
        result = []
        for part in self.parts:
            mine = [n for n in part.files if self._reads(adapter, self.languages.get(n))]
            if not mine:
                continue
            if adapter.scope == "part":
                if self._touched(adapter, part.part.path):
                    used = sorted({self.languages[n] for n in mine if n in self.languages})
                    rules = (
                        self.rules(part.part.kind, *used)
                        if adapter.languages
                        else self.rules(part.part.kind)
                    )
                    result.append(_Unit(part.part.path, tuple(mine), rules))
                continue
            if self.changed is not None:
                mine = [n for n in mine if n in self.changed]
            groups: dict[str, list[str]] = {}
            for name in mine:
                groups.setdefault(self.languages[name] if adapter.languages else "", []).append(
                    name
                )
            for language, names in sorted(groups.items()):
                rules = self.rules(part.part.kind, *([language] if language else []))
                result.append(_Unit(part.part.path, tuple(names), rules))
        return result

    def _repository_units(self, adapter: Adapter) -> list[_Unit]:
        files = tuple(
            sorted(
                n
                for p in self.parts
                for n in p.files
                if self._reads(adapter, self.languages.get(n))
            )
        )
        if not files or not self._touched(adapter, ""):
            return []
        kind = next((p.part.kind for p in self.parts if p.part.path == ""), "")
        used = sorted({self.languages[n] for n in files if n in self.languages})
        rules = self.rules(kind, *used) if adapter.languages else self.rules(kind)
        return [_Unit("", files, rules)]

    @staticmethod
    def _reads(adapter: Adapter, language: str | None) -> bool:
        return not adapter.languages or language in adapter.languages

    def _touched(self, adapter: Adapter, part_path: str) -> bool:
        """Whether anything the tool reads below ``part_path`` was changed or removed."""
        if self.changed is None:
            return True
        return any(
            name.startswith(part_path)
            and self._reads(adapter, self.languages.get(name) or language_of(name, b""))
            for name in self.changed
        )


class _Run:
    def __init__(
        self,
        repository: _Repository,
        executor: Executor,
        cache: ResultCache | None,
        parallel: int,
        *,
        scratch: Path | None = None,
        isolated: Isolated | None = None,
    ) -> None:
        self.repository = repository
        self.executor = executor
        self.scratch = scratch
        self.isolated = isolated
        self.cache = cache
        self.slots = asyncio.Semaphore(max(1, parallel))
        self.versions: dict[str, str] = {}
        self.notes: list[str] = []

    def _folder(self, kind: int = 0) -> tempfile.TemporaryDirectory[str]:
        """A new folder for configuration (``kind`` 0) or output (1), below scratch."""
        parent = None if self.scratch is None else scratch_folders(self.scratch)[kind]
        return tempfile.TemporaryDirectory(prefix="quality-guard-", dir=parent)

    async def _execute(
        self, adapter: Adapter, argv: Sequence[str], cwd: Path, executor: Executor
    ) -> ProcessResult:
        async with self.slots:
            result = await executor.run(argv, cwd, adapter.timeout)
        if result.timed_out:
            raise AdapterError("timed out")
        if result.exit_code is None or result.exit_code < 0:
            signal_number = -(result.exit_code or 0)
            raise AdapterError(f"could not be run: stopped by signal {signal_number}")
        if result.exit_code in (126, 127):
            raise AdapterError(f"could not be run: {_first_line(result.stderr)}")
        if result.truncated:
            raise AdapterError("printed too much output")
        return result

    async def tool(self, adapter: Adapter) -> list[Finding]:
        """Everything one tool finds, across all its units."""
        root = self.repository.root
        units = []
        blocked: list[Finding] = []
        for unit in self.repository.units(adapter):
            # Not run yet: there is no configuration folder, and nothing may be written.
            probe = RunUnit(
                root,
                unit.part_path,
                unit.files,
                unit.rules,
                Path(os.devnull),
                self.repository.house.root,
            )
            if not adapter.applies(probe):
                continue
            _check_settings(adapter, unit.rules.get(adapter.name))
            reason = adapter.skip_reason(probe)
            if reason:
                self.notes.append(f"{adapter.name}: {reason}")
                if adapter.required:
                    where = f"{unit.part_path}: " if unit.part_path else ""
                    rule = f"{adapter.name}/not-run"
                    found = Finding(adapter.name, rule, "", 0, f"{where}{reason}")
                    blocked += _with_level([found], unit.rules.get(adapter.name))
                continue
            units.append(unit)
        if not units:
            return blocked
        # Outside the checkout: a version probe must not read files of the repository.
        with self._folder() as folder:
            version = await self._execute(
                adapter, adapter.version_argv(), Path(folder), self.executor
            )
        self.versions[adapter.name] = adapter.version_from(version.stdout)
        batches = await asyncio.gather(*(self._isolated_unit(adapter, unit) for unit in units))
        return blocked + [finding for batch in batches for finding in batch]

    async def _isolated_unit(self, adapter: Adapter, unit: _Unit) -> list[Finding]:
        """A tool that runs repository code gets a new sandbox for every unit."""
        if not (adapter.runs_code and self.isolated):
            return await self._unit(adapter, unit, self.executor)
        async with self.isolated() as executor:
            return await self._unit(adapter, unit, executor)

    async def _unit(self, adapter: Adapter, unit: _Unit, executor: Executor) -> list[Finding]:
        found: list[Finding] = []
        keys: dict[str, str] = {}
        files = unit.files
        if self.cache and adapter.scope == "files" and adapter.cacheable:
            keys = {name: self._key(adapter, unit, name) for name in files}
            missing = []
            for name in files:
                cached = self.cache.get(keys[name])
                if cached is None:
                    missing.append(name)
                else:
                    found += cached
            files = tuple(missing)
            if not files:
                return found
        size = BATCH if adapter.scope == "files" else max(1, len(files))
        batches = [files[start : start + size] for start in range(0, len(files), size)]
        results = await asyncio.gather(
            *(self._batch(adapter, replace(unit, files=batch), executor) for batch in batches)
        )
        for batch, findings in zip(batches, results, strict=True):
            found += findings
            # Only cache a batch whose findings all belong to one of its files.
            if keys and self.cache and all(f.path in batch for f in findings):
                for name in batch:
                    self.cache.put(keys[name], [f for f in findings if f.path == name])
        return found

    async def _batch(self, adapter: Adapter, unit: _Unit, executor: Executor) -> list[Finding]:
        with self._folder() as folder, self._folder(1) as output:
            run = RunUnit(
                self.repository.root,
                unit.part_path,
                unit.files,
                unit.rules,
                Path(folder),
                self.repository.house.root,
                Path(output),
            )
            adapter.render(run)
            result = await self._execute(adapter, adapter.argv(run), adapter.cwd(run), executor)
            return _with_level(adapter.parse(result, run), unit.rules.get(adapter.name))

    def _key(self, adapter: Adapter, unit: _Unit, name: str) -> str:
        config = json.dumps(
            [__version__, adapter.name, self.repository.house_hash, unit.part_path, unit.rules],
            sort_keys=True,
            default=str,
        )
        content = (self.repository.root / name).read_bytes()
        file_hash = hashlib.sha256(name.encode("utf-8", "surrogateescape") + b"\0" + content)
        return cache_key(
            self.versions[adapter.name],
            hashlib.sha256(config.encode()).hexdigest(),
            file_hash.hexdigest(),
        )


def _check_settings(adapter: Adapter, section: object) -> None:
    """Stop at a setting that would be accepted and then do nothing."""
    if not isinstance(section, Mapping):
        return
    level = section.get("level", "error")
    if level not in ("error", "warning", "note"):
        raise AdapterError(f"rules: {adapter.name}.level: has to be error, warning or note")
    if adapter.keys is not None:
        unknown = sorted(set(section) - adapter.keys - {"enabled", "level", "warn-rules"})
        if unknown:
            raise AdapterError(f"rules: {adapter.name}.{unknown[0]}: this setting has no effect")


def _with_level(findings: list[Finding], section: object) -> list[Finding]:
    """``level`` sets the level of all findings of a tool, ``warn-rules`` of single ones."""
    if not isinstance(section, Mapping):
        return findings
    level = section.get("level")
    if level in ("error", "warning", "note"):
        findings = [replace(finding, level=level) for finding in findings]
    soft = section.get("warn-rules") or ()
    return [replace(f, level="warning") if f.rule in soft else f for f in findings]


def _first_line(text: str) -> str:
    return text.strip().split("\n", 1)[0][:300]


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts:
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _shown(name: str) -> str:
    """A file name as text, also when it is not valid UTF-8."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def _load(
    checkout: Path,
    house: HouseRules,
    changed: Collection[str] | None,
    tracked: Sequence[str] | None = None,
) -> _Repository:
    root = checkout.resolve()
    repo = load_repo_file(root, house)
    listing = split_files(root) if tracked is None else sort_files(root, tracked)

    def kept(names: Collection[str]) -> list[str]:
        return [n for n in names if not (repo and repo.excludes(n))]

    files = kept(listing.files)
    unreadable = kept(listing.unreadable)
    present = set(files)
    if changed is not None:
        changed = kept(changed)
        changed += [_shown(n) for n in changed]

    def read(name: str) -> str:
        return (root / name).read_text(encoding="utf-8", errors="replace")

    parts = assign_parts(files, repo, lambda n: read(n) if n in present else "")
    languages: dict[str, str] = {}
    for part in parts:
        languages |= part_languages(part, lambda name: read_head(root / name))
    return _Repository(
        root,
        house,
        repo,
        parts,
        languages,
        None if changed is None else frozenset(changed),
        unreadable=unreadable,
        tracked=kept(listing.tracked),
    )


def _unreadable(repository: _Repository) -> list[Finding]:
    message = "not readable as UTF-8 text, so no tool has checked it"
    return [
        Finding("house", "house/unreadable", _shown(name), 0, message)
        for name in repository.unreadable
        if repository.changed is None or name in repository.changed
    ]


def _suppressions(repository: _Repository) -> list[Finding]:
    findings = []
    for part in repository.parts:
        for name in part.files:
            if repository.changed is not None and name not in repository.changed:
                continue
            language = repository.languages.get(name, "")
            rules = repository.rules(part.part.kind, *([language] if language else []))
            allowed = rules.get("house", {}).get("suppressions", {}).get("allow", ())
            text = (repository.root / name).read_text(encoding="utf-8", errors="replace")
            findings += find_suppressions(name, text, language, allowed)
    return findings


def _root_rules(repository: _Repository) -> dict[str, Any]:
    kind = next((p.part.kind for p in repository.parts if p.part.path == ""), "")
    return repository.rules(kind)


def _layout(repository: _Repository) -> list[Finding]:
    return check_layout([_shown(n) for n in repository.tracked], _root_rules(repository))


def _override_changed(repository: _Repository) -> list[Finding]:
    """A change of the rules is worth a look, even when it has a reason."""
    if repository.changed is None or REPO_FILE not in repository.changed:
        return []
    message = "this change sets its own rules; a person should look at the reasons"
    return [Finding("house", "house/override-changed", REPO_FILE, 0, message, "warning")]


def scratch_folders(scratch: Path) -> tuple[Path, Path]:
    """The folders below ``scratch`` for rendered configuration and for tool output.

    A sandbox mounts the first read-only and the second writable, so a tool can write
    its report but not change the configuration of another tool.
    """
    config, output = scratch / "config", scratch / "output"
    for folder in (scratch, config, output):
        folder.mkdir(mode=0o700, exist_ok=True)
    return config, output


async def scan(
    checkout: Path,
    house: HouseRules,
    mode: Mode,
    executor: Executor,
    *,
    changed: Collection[str] | None = None,
    cache: ResultCache | None = None,
    adapters: Sequence[Adapter] = ADAPTERS,
    trials: Mapping[str, str] = TRIALS,
    parallel: int = os.cpu_count() or 2,
    titles: Sequence[str] = (),
    tracked: Sequence[str] | None = None,
    scratch: Path | None = None,
    isolated: Isolated | None = None,
) -> ScanResult:
    """Scan a checkout. In check mode only findings about ``changed`` files are returned.

    ``tracked`` names the files when the checkout has no Git data. Temporary folders are
    made below ``scratch``. Tools that run repository code get an executor of their own
    from ``isolated``, one per unit, after every other tool has finished.
    """
    if mode is Mode.CHECK and changed is None:
        raise ValueError("check mode needs the changed files")
    started = time.monotonic()
    repository = _load(checkout, house, changed if mode is Mode.CHECK else None, tracked)
    if cache:
        repository.house_hash = _tree_hash(house.root)
    run = _Run(repository, executor, cache, parallel, scratch=scratch, isolated=isolated)
    late = [a for a in adapters if a.runs_code and isolated]
    first = [a for a in adapters if not (a.runs_code and isolated)]
    done: dict[int, list[Finding] | BaseException] = {}
    for group in (first, late):
        results = await asyncio.gather(*(run.tool(a) for a in group), return_exceptions=True)
        done |= {id(a): r for a, r in zip(group, results, strict=True)}
    outcomes = [done[id(adapter)] for adapter in adapters]

    findings = _unreadable(repository) + _suppressions(repository) + _layout(repository)
    findings += _override_changed(repository) + check_titles(titles, _root_rules(repository))
    trial_findings: list[Finding] = []
    problems: list[str] = []
    for adapter, outcome in zip(adapters, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            text = (
                str(outcome)
                if isinstance(outcome, AdapterError)
                else f"{type(outcome).__name__}: {outcome}"
            )
            (run.notes if adapter.name in trials else problems).append(f"{adapter.name}: {text}")
        elif adapter.name in trials:
            trial_findings += outcome
        else:
            findings += outcome
    if problems:
        raise ScanError(problems)

    lines: dict[str, list[str]] = {}

    def source(name: str) -> list[str]:
        if name not in lines:
            path = repository.root / name
            readable = name in repository.languages or (name and path.is_file())
            lines[name] = (
                path.read_text(encoding="utf-8", errors="replace").splitlines() if readable else []
            )
        return lines[name]

    def report(items: list[Finding]) -> tuple[Finding, ...]:
        if repository.repo:
            # Tools that look at a whole folder can still see an excluded file.
            skipped = repository.repo.excludes
            items = [f for f in items if not (f.path and skipped(f.path))]
        if repository.changed is not None:
            items = [f for f in items if not f.path or f.path in repository.changed]
        ordered = sorted(set(items), key=lambda f: (f.path, f.line, f.tool, f.rule, f.message))
        return tuple(with_fingerprints(ordered, source))

    return ScanResult(
        findings=report(findings),
        trial_findings=report(trial_findings),
        overrides=tuple(repository.repo.override if repository.repo else ()),
        suggested_parts=tuple(p for p in repository.parts if p.suggested),
        tools=dict(sorted(run.versions.items())),
        notes=tuple(sorted(set(run.notes))),
        seconds=time.monotonic() - started,
        excluded=tuple(repository.repo.exclude if repository.repo else ()),
    )
