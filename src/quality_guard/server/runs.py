"""The life of a run: requested, maybe waiting for a baseline, run, judged, reported.

The controller never runs a tool. It decides when a run is due, which baseline a check
is compared with, whether the result passes the gate, and what the platform is told.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel

from quality_guard.gate import GateSetting, decide_gate
from quality_guard.platforms.base import Platform, PlatformError, StatusState
from quality_guard.server.state import Controller, Rules
from quality_guard.server.store import (
    Baseline,
    Mode,
    NewRun,
    Repository,
    Run,
    RunState,
)
from quality_guard.wire import (
    Completion,
    GitCredential,
    Order,
    RepositoryRef,
    RulesRef,
    RunResult,
)

log = logging.getLogger(__name__)

MAX_FINDINGS = 20_000
SILENT_FOR = timedelta(minutes=10)


class StoredResult(BaseModel):
    """What the store keeps of a finished run."""

    result: RunResult
    failing: list[str]  # fingerprints of the findings that fail the gate


class RunError(Exception):
    """A run cannot be requested, or its result cannot be used."""


def _count(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def judge(
    result: RunResult,
    mode: Mode,
    setting: GateSetting,
    baseline: frozenset[str] | None,
) -> tuple[Literal["pass", "fail"], str]:
    """Whether a result passes, and a short sentence for the commit status."""
    conclusion, summary, _ = verdict(result, mode, setting, baseline)
    return conclusion, summary


def verdict(
    result: RunResult,
    mode: Mode,
    setting: GateSetting,
    baseline: frozenset[str] | None,
) -> tuple[Literal["pass", "fail"], str, tuple[str, ...]]:
    """``judge``, and the fingerprints of the findings that fail.

    A full run with the gate ``new-findings`` and no earlier baseline is the first one:
    it records what is there and passes.
    """
    findings = [f.to_finding() for f in result.findings]
    if setting is GateSetting.NEW_FINDINGS and baseline is None:
        if mode == "full":
            return "pass", f"first full scan: {_count(len(findings), 'finding')} recorded", ()
        raise ValueError("a check with the gate 'new-findings' needs a baseline")
    changed = None if result.changed is None else frozenset(result.changed)
    gate = decide_gate(findings, setting, changed, baseline)
    failing = len(gate.failing)
    if setting is GateSetting.NEW_FINDINGS:
        assert baseline is not None
        known = sum(1 for f in findings if f.level == "error" and f.fingerprint in baseline)
        head = _count(failing, "new finding") if failing else "no new findings"
        summary = f"{head} ({known} known)"
    elif setting is GateSetting.TOUCHED_FILES_CLEAN:
        summary = f"{_count(failing, 'finding')} in changed files" if failing else "clean"
    else:
        summary = _count(failing, "finding") if failing else "clean"
    failing_ids = tuple(f.fingerprint for f in gate.failing)
    return ("pass" if gate.passed else "fail"), summary, failing_ids


class Runs:
    def __init__(self, controller: Controller) -> None:
        self.controller = controller
        self.store = controller.store

    @asynccontextmanager
    async def _platform(self, repository: Repository) -> AsyncIterator[Platform]:
        platform = self.controller.platform(repository)
        try:
            yield platform
        finally:
            await platform.aclose()

    def _rules(self) -> Rules:
        rules = self.controller.rules()
        if rules is None:
            raise RunError("no house rules are chosen yet (PUT /api/v1/admin/rules)")
        return rules

    def _repository(self, run: Run) -> Repository:
        repository = self.store.repository(run.repository_id)
        if repository is None:
            raise RunError(f"run {run.id} belongs to no repository")
        return repository

    def _fresh(self, run_id: int) -> Run:
        run = self.store.run(run_id)
        if run is None:
            raise RunError(f"run {run_id} is gone")
        return run

    # --- requests -------------------------------------------------------------------

    async def request(
        self,
        repository: Repository,
        mode: Mode,
        sha: str,
        *,
        base: str = "",
        branch: str = "",
        fetch_ref: str = "",
        pr: int | None = None,
        titles: Sequence[str] = (),
        ai: bool = True,
    ) -> Run:
        """A run of ``sha``; the open run that checks the same already, if there is one."""
        rules = self._rules()
        titles = tuple(titles)
        if mode == "full":
            if not branch:
                raise RunError("a full run needs its branch")
            base = ""
        else:
            base = base or repository.default_branch
        fetch_ref = fetch_ref or await self._fetch_ref(repository, branch, pr)
        existing = self.store.find_open_run(repository.id, mode, sha, base, rules_sha=rules.sha)
        if existing is not None:
            joined = tuple(dict.fromkeys(existing.titles + titles))
            if joined == existing.titles:
                return existing
            if existing.state is not RunState.RUNNING:
                self.store.update_run(existing.id, titles=joined, pr=existing.pr or pr)
                return self._fresh(existing.id)
            # It runs with the old title already: a new run checks the new one.
            self.store.update_run(existing.id, state=RunState.SUPERSEDED, status_due=False)
            titles, pr = joined, existing.pr or pr
        if mode == "check" and pr is not None:
            self._supersede(repository, pr)
        # Added as waiting, so no runner takes it before it is placed.
        run = self.store.add_run(
            NewRun(
                repository.id,
                mode,
                sha,
                base,
                branch,
                fetch_ref,
                rules.sha,
                pr=pr,
                titles=titles,
                ai=ai,
                state=RunState.WAITING,
            )
        )
        if mode == "check":
            await self._place(run, repository)
        else:
            self.store.update_run(run.id, state=RunState.QUEUED)
        run = self._fresh(run.id)
        await self._post(run)
        return self._fresh(run.id)

    async def _fetch_ref(self, repository: Repository, branch: str, pr: int | None) -> str:
        """The ref a runner fetches; "" lets it fetch the commit itself."""
        if pr is not None:
            async with self._platform(repository) as platform:
                return platform.head_ref(pr)
        return f"refs/heads/{branch}" if branch else ""

    def _supersede(self, repository: Repository, pr: int) -> None:
        """A newer commit of a pull request makes its checks that did not start moot."""
        for older in self.store.open_runs(repository.id):
            waiting = older.state in (RunState.QUEUED, RunState.WAITING)
            if older.mode == "check" and older.pr == pr and waiting:
                self.store.update_run(older.id, state=RunState.SUPERSEDED, status_due=False)

    @staticmethod
    def _wants_baseline(repository: Repository) -> bool:
        """Without its own gate a repository takes the rules' gate, which is only known
        after the scan; it is treated as ``new-findings``, the default."""
        return repository.gate in ("", GateSetting.NEW_FINDINGS.value)

    def _baseline(self, repository: Repository, run: Run) -> Baseline | None:
        found = self.store.baseline(repository.id, run.base)
        return found if found is not None and found.rules_sha == run.rules_sha else None

    async def _place(self, run: Run, repository: Repository) -> None:
        """A check runs at once, or waits for a full run that makes its baseline."""
        if not self._wants_baseline(repository) or self._baseline(repository, run):
            self.store.update_run(run.id, state=RunState.QUEUED, waiting_for=None)
            return
        try:
            full = await self._full_run(repository, run.base)
        except (PlatformError, RunError) as error:
            self._finish_error(run, f"the full scan of {run.base} could not start: {error}")
            return
        self.store.update_run(run.id, state=RunState.WAITING, waiting_for=full.id)

    async def _full_run(self, repository: Repository, branch: str) -> Run:
        rules = self._rules()
        for run in self.store.open_runs(repository.id):
            if run.mode == "full" and run.branch == branch and run.rules_sha == rules.sha:
                return run
        async with self._platform(repository) as platform:
            sha = await platform.resolve(branch)
        return await self.request(repository, "full", sha, branch=branch)

    async def queue_full_all(self) -> None:
        """New rules: every watched branch needs a new baseline, every open check waits."""
        rules = self._rules()
        for repository in self.store.repositories():
            if not repository.enabled:
                continue
            for branch in repository.watched:
                try:
                    await self._full_run(repository, branch)
                except PlatformError as error:
                    log.warning("no full run of %s@%s: %s", repository.full_name, branch, error)
            for run in self.store.open_runs(repository.id):
                moved = run.mode == "check" and run.state is not RunState.RUNNING
                if moved and run.rules_sha != rules.sha:
                    self.store.update_run(run.id, rules_sha=rules.sha)
                    await self._place(self._fresh(run.id), repository)
                    await self._post(self._fresh(run.id))

    # --- orders and results ---------------------------------------------------------

    async def order(self, run: Run) -> Order:
        """What a runner needs for this run, with credentials of this moment."""
        repository = self._repository(run)
        rules = self._rules()
        connection = self.store.connection(repository.connection_id)
        assert connection is not None
        async with self._platform(repository) as platform:
            info = await platform.repository()
            credential = await platform.credential()
        rules_platform = self.controller.platform_for(rules.connection_id, rules.repository)
        try:
            rules_credential = await rules_platform.credential()
        finally:
            await rules_platform.aclose()
        rules_connection = self.store.connection(rules.connection_id)
        return Order(
            run_id=run.id,
            repository=RepositoryRef(
                kind=connection.kind,
                base_url=connection.base_url,
                full_name=repository.full_name,
                clone_url=info.clone_url,
                default_branch=repository.default_branch,
                ca_pem=connection.ca_pem,
            ),
            credential=GitCredential(username=credential.username, token=credential.token),
            rules=RulesRef(
                clone_url=rules.clone_url,
                sha=run.rules_sha,
                credential=GitCredential(
                    username=rules_credential.username, token=rules_credential.token
                ),
                ca_pem=rules_connection.ca_pem if rules_connection else "",
            ),
            mode=run.mode,
            sha=run.sha,
            base=run.base,
            fetch_ref=run.fetch_ref,
            titles=list(run.titles),
            overrides_from=repository.overrides_from,
            prepare=repository.prepare,
        )

    async def complete(self, run_id: int, completion: Completion) -> None:
        run = self.store.run(run_id)
        if run is None or run.state is not RunState.RUNNING:
            return  # superseded, or taken from a runner that went silent
        try:
            repository = self._repository(run)
            result = self._accept(run, completion)
            setting = self._gate(repository, result)
        except RunError as error:
            await self._fail(run, str(error))
            return
        if run.mode == "full":
            before = self.store.baseline(repository.id, run.branch)
            prior = before.fingerprints if before and before.rules_sha == run.rules_sha else None
            conclusion, summary, failing = verdict(result, "full", setting, prior)
            fingerprints = frozenset(f.fingerprint for f in result.findings)
            self.store.put_baseline(
                repository.id, run.branch, Baseline(run.sha, run.rules_sha, run.id, fingerprints)
            )
            self._finish(run, conclusion, summary, result, failing)
            await self._post(self._fresh(run.id))
            for waiting in self._waiting_on(run):
                self.store.update_run(waiting.id, state=RunState.QUEUED, waiting_for=None)
                await self._post(self._fresh(waiting.id))
            return
        baseline: frozenset[str] | None = None
        if setting is GateSetting.NEW_FINDINGS:
            found = self._baseline(repository, run)
            if found is None:
                # The rules moved on while it ran: it runs again under the new rules,
                # once there is a baseline made with them.
                try:
                    self.store.update_run(run.id, rules_sha=self._rules().sha)
                except RunError as error:
                    await self._fail(run, str(error))
                    return
                await self._place(self._fresh(run.id), repository)
                await self._post(self._fresh(run.id))
                return
            baseline = found.fingerprints
        conclusion, summary, failing = verdict(result, "check", setting, baseline)
        self._finish(run, conclusion, summary, result, failing)
        await self._post(self._fresh(run.id))

    def _accept(self, run: Run, completion: Completion) -> RunResult:
        if not completion.ok:
            raise RunError(completion.error or "the runner gave no reason")
        result = completion.result
        if result is None:
            raise RunError("the runner sent no result")
        if result.sha != run.sha:
            raise RunError(f"the runner scanned {result.sha[:7]}, not {run.sha[:7]}")
        if len(result.findings) + len(result.trial_findings) > MAX_FINDINGS:
            raise RunError(f"more than {MAX_FINDINGS} findings; the rules need a look")
        return result

    @staticmethod
    def _gate(repository: Repository, result: RunResult) -> GateSetting:
        chosen = repository.gate or result.gate or GateSetting.NEW_FINDINGS.value
        try:
            return GateSetting(chosen)
        except ValueError as error:
            raise RunError(f"rules: house.gate: unknown setting {chosen!r}") from error

    def _finish(
        self,
        run: Run,
        conclusion: Literal["pass", "fail"],
        summary: str,
        result: RunResult,
        failing: Sequence[str],
    ) -> None:
        self.store.finish(
            run.id,
            RunState.DONE,
            conclusion,
            summary=summary,
            result=StoredResult(result=result, failing=list(failing)).model_dump(mode="json"),
        )

    def _finish_error(self, run: Run, error: str) -> None:
        self.store.finish(run.id, RunState.ERROR, "", error=error)

    def _waiting_on(self, run: Run) -> list[Run]:
        return [
            r
            for r in self.store.open_runs(run.repository_id)
            if r.state is RunState.WAITING and r.waiting_for == run.id
        ]

    async def _fail(self, run: Run, error: str) -> None:
        self._finish_error(run, error)
        await self._post(self._fresh(run.id))
        if run.mode == "full":
            for waiting in self._waiting_on(run):
                self._finish_error(waiting, f"the full scan of {run.branch} failed: {error}")
                await self._post(self._fresh(waiting.id))

    # --- the clock and the platform -------------------------------------------------

    async def sweep(self) -> None:
        """Takes runs from silent runners and posts statuses that could not be posted."""
        for run in self.store.requeue_stale(SILENT_FOR):
            if run.state is RunState.ERROR:
                await self._fail(run, run.error)
        for run in self.store.runs_with_status_due():
            await self._post(run)

    def _status(self, run: Run) -> tuple[StatusState, str]:
        if run.state is RunState.DONE:
            return ("success" if run.conclusion == "pass" else "failure"), run.summary
        if run.state is RunState.ERROR:
            return "error", f"could not finish: {run.error}"
        if run.state is RunState.WAITING:
            return "pending", f"waiting for a full scan of {run.base}"
        return "pending", "running" if run.state is RunState.RUNNING else "queued"

    async def _post(self, run: Run) -> None:
        if run.state is RunState.SUPERSEDED:
            self.store.update_run(run.id, status_due=False)
            return
        repository = self._repository(run)
        state, description = self._status(run)
        url = f"{self.controller.public_url.rstrip('/')}/api/v1/runs/{run.id}"
        try:
            async with self._platform(repository) as platform:
                await platform.set_status(
                    run.sha, f"quality-guard/{run.mode}", state, description, url
                )
        except PlatformError as error:
            log.warning("status of run %s not posted: %s", run.id, error)
            return
        now = self._fresh(run.id)
        # Something else may have moved the run while the status was on its way.
        if (now.state, now.conclusion, now.waiting_for) == (
            run.state,
            run.conclusion,
            run.waiting_for,
        ):
            self.store.update_run(run.id, status_due=False)
