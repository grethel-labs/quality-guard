"""One run on a runner: fetch the commit and the rules, scan in the sandbox, report.

Git's data, the checkout, the rules and the scratch folder are kept apart below the
run's work folder. Tools see the checkout, the rules and the rendered configuration
read-only; the only folder they may write is the output folder below scratch.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import time
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path

from quality_guard import __version__
from quality_guard.adapters.base import Adapter
from quality_guard.adapters.registry import ADAPTERS, TRIALS
from quality_guard.cache import ResultCache
from quality_guard.execute import Executor
from quality_guard.rules.effective import effective_rules
from quality_guard.rules.house import load_house
from quality_guard.rules.repofile import REPO_FILE, load_repo_file
from quality_guard.runner.git import Git
from quality_guard.runner.prepare import Prepared, plan_steps, prepare
from quality_guard.runner.sandbox import Limits, Mount, Sandbox
from quality_guard.scan import Mode, ScanResult, scan, scratch_folders
from quality_guard.wire import FindingWire, GitCredential, Order, Reason, RunResult

LogSink = Callable[[str], None]
# A sandbox with these mounts and environment; with a proxy socket, its way out is the proxy.
SandboxFactory = Callable[
    [Sequence[Mount], Mapping[str, str], Path | None], AbstractAsyncContextManager[Executor]
]


@dataclass(frozen=True)
class ToolsConfig:
    image: str | Path  # a path: a folder with the tools image's files (see Sandbox)
    limits: Limits
    cache: Path
    parallel: int = os.cpu_count() or 2
    podman: str = "podman"
    adapters: Sequence[Adapter] = ADAPTERS
    # None: a Podman sandbox from ``image``; tests put a stand-in here.
    sandbox: SandboxFactory | None = field(default=None, compare=False)

    @property
    def salt(self) -> str:
        """Names the tools: installed dependencies are not reused with other tools.
        A root folder comes with this program's image, so the version names it."""
        if isinstance(self.image, Path):
            return f"{self.image}@{__version__}"
        return self.image

    def open_sandbox(
        self, mounts: Sequence[Mount], env: Mapping[str, str], relay: Path | None = None
    ) -> AbstractAsyncContextManager[Executor]:
        if self.sandbox is not None:
            return self.sandbox(mounts, env, relay)
        return _podman(self, mounts, env, relay)


@contextlib.asynccontextmanager
async def _podman(
    tools: ToolsConfig, mounts: Sequence[Mount], env: Mapping[str, str], relay: Path | None
) -> AsyncGenerator[Executor]:
    box = Sandbox(tools.image, mounts, env, tools.limits, podman=tools.podman, relay=relay)
    async with box:
        yield box


def cache_folder(root: Path, order: Order) -> Path:
    """A folder per repository, named so that a person can tell which it is."""
    repository = order.repository
    readable = re.sub(r"[^A-Za-z0-9._-]", "_", repository.full_name)[:80]
    key = f"{repository.kind}\n{repository.base_url}\n{repository.full_name}"
    return root / f"{readable}-{hashlib.sha256(key.encode()).hexdigest()[:12]}"


def _git(work: Path, name: str, url: str, credential: GitCredential, ca_pem: str) -> Git:
    ca_file = None
    if ca_pem:
        ca_file = work / f"{name}-ca.pem"
        ca_file.write_text(ca_pem, encoding="ascii")
    return Git(
        work / f"{name}-git", work / name, url, credential, ca_file=ca_file, home=work / "home"
    )


def _use_base_overrides(checkout: Path, tracked: list[str], content: bytes | None) -> list[str]:
    """Puts the base's ``.quality-guard.yaml`` in place of the head's."""
    target = checkout / REPO_FILE
    target.unlink(missing_ok=True)
    rest = [name for name in tracked if name != REPO_FILE]
    if content is None:
        return rest
    target.write_bytes(content)
    return [*rest, REPO_FILE]


def _gate(checkout: Path, rules: Path) -> str:
    house = load_house(rules)
    repo = load_repo_file(checkout, house)
    kind = next((p.kind for p in repo.parts if p.path == ""), "") if repo else ""
    value = effective_rules(house, repo, kind).get("house", {}).get("gate")
    return str(value or "")


def _result(
    order: Order, base_sha: str, changed: list[str] | None, scanned: ScanResult
) -> RunResult:
    return RunResult(
        sha=order.sha,
        base_sha=base_sha,
        changed=changed,
        findings=[FindingWire.of(f) for f in scanned.findings],
        trial_findings=[FindingWire.of(f) for f in scanned.trial_findings],
        tools=dict(scanned.tools),
        notes=list(scanned.notes),
        overrides=[Reason(path=o.path, reason=o.reason) for o in scanned.overrides],
        excluded=[Reason(path=e.path, reason=e.reason) for e in scanned.excluded],
        seconds=round(scanned.seconds, 1),
    )


async def execute(order: Order, work: Path, log: LogSink, tools: ToolsConfig) -> RunResult:
    """Carries out one order in ``work``, a private folder the caller removes afterwards."""
    started = time.monotonic()
    repository = _git(
        work, "checkout", order.repository.clone_url, order.credential, order.repository.ca_pem
    )
    rules = _git(work, "rules", order.rules.clone_url, order.rules.credential, order.rules.ca_pem)
    log(f"fetching {order.repository.full_name} at {order.sha[:12]}\n")
    await repository.checkout(order.fetch_ref, order.sha)
    log(f"fetching the rules at {order.rules.sha[:12]}\n")
    await rules.checkout("", order.rules.sha)
    tracked = await repository.tracked()
    base_sha, changed, titles = "", None, list(order.titles)
    if order.mode == "check":
        base_sha, names = await repository.changed(order.base)
        changed = sorted(names)
        titles += await repository.titles(base_sha)
        if order.overrides_from == "base":
            base_file = await repository.file(base_sha, REPO_FILE)
            tracked = _use_base_overrides(repository.tree, tracked, base_file)
        log(f"{len(changed)} files changed since {base_sha[:12]}\n")
    gate = _gate(repository.tree, rules.tree)
    prepared = Prepared()
    if order.prepare:
        steps = plan_steps(repository.tree, tracked, salt=tools.salt)
        if steps:
            log(f"installing dependencies for {len(steps)} lock files\n")
            deps = cache_folder(tools.cache / "deps", order)
            prepared = await prepare(steps, repository.tree, deps, tools.open_sandbox)
    scratch = work / "scratch"
    config, output = scratch_folders(scratch)
    mounts = [
        Mount(repository.tree),
        Mount(rules.tree),
        Mount(config),
        Mount(output, writable=True),
        *prepared.mounts,
    ]
    env = prepared.env
    cache = ResultCache(cache_folder(tools.cache, order))
    log(f"scanning {len(tracked)} files\n")
    async with tools.open_sandbox(mounts, env) as shared:
        scanned = await scan(
            repository.tree,
            load_house(rules.tree),
            Mode(order.mode),
            shared,
            changed=changed,
            cache=cache,
            adapters=tools.adapters,
            trials=TRIALS if tools.adapters is ADAPTERS else {},
            parallel=tools.parallel,
            titles=titles,
            tracked=tracked,
            scratch=scratch,
            isolated=lambda: tools.open_sandbox(mounts, env),
        )
    result = _result(order, base_sha, changed, scanned)
    result.notes += prepared.notes
    result.gate = gate
    log(f"{len(result.findings)} findings in {time.monotonic() - started:.0f} s\n")
    return result
