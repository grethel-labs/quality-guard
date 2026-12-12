from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fake_platform import FakePlatform, FakePlatforms
from fakes import FakeClock
from quality_guard.findings import Level
from quality_guard.gate import GateSetting
from quality_guard.server.runs import MAX_FINDINGS, Runs, judge
from quality_guard.server.state import Controller, Rules, open_controller
from quality_guard.server.store import Baseline, Repository, Run, RunState
from quality_guard.wire import Completion, FindingWire, RunResult

MAIN = "m" * 40
HEAD = "h" * 40


def finding(fingerprint: str, path: str = "a.py", level: Level = "error") -> FindingWire:
    return FindingWire(
        tool="ruff", rule="E1", path=path, line=1, message="m", level=level, fingerprint=fingerprint
    )


def result(
    sha: str, *fingerprints: str, gate: str = "", changed: list[str] | None = None
) -> RunResult:
    return RunResult(
        sha=sha, findings=[finding(f) for f in fingerprints], gate=gate, changed=changed
    )


class World:
    def __init__(self, controller: Controller, runs: Runs, clock: FakeClock) -> None:
        self.controller = controller
        self.runs = runs
        self.clock = clock
        self.store = controller.store
        self.runner = self.store.create_runner("r", "hash")

    @property
    def platform(self) -> FakePlatform:
        platforms = self.controller.platforms
        assert isinstance(platforms, FakePlatforms)
        return platforms.by_name["acme/app"]

    def repository(self) -> Repository:
        found = self.store.repositories("acme/app")[0]
        return found

    def fresh(self, run: Run) -> Run:
        found = self.store.run(run.id)
        assert found is not None
        return found

    def full_runs(self) -> list[Run]:
        return [r for r in self.store.runs(self.repository().id, 100) if r.mode == "full"]

    async def finish(self, run: Run, outcome: RunResult | Completion) -> Run:
        """Lets the runner take exactly this run and hand in the outcome."""
        others = [r for r in self.store.runs_in(RunState.QUEUED) if r.id != run.id]
        for other in others:
            self.store.update_run(other.id, state=RunState.WAITING)
        claimed = self.store.claim(self.runner)
        for other in others:
            self.store.update_run(other.id, state=RunState.QUEUED)
        assert claimed is not None
        assert claimed.id == run.id
        completion = (
            outcome if isinstance(outcome, Completion) else Completion(ok=True, result=outcome)
        )
        await self.runs.complete(claimed.id, completion)
        return self.fresh(run)

    async def baseline(self, *fingerprints: str) -> None:
        """A finished full run of main."""
        full = await self.runs.request(self.repository(), "full", MAIN, branch="main")
        await self.finish(full, result(MAIN, *fingerprints))

    def statuses(self, sha: str) -> list[tuple[str, str, str]]:
        return [(c, s, d) for (h, c, s, d, _) in self.platform.statuses if h == sha]


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    platforms = FakePlatforms()
    clock = FakeClock()
    controller = open_controller(tmp_path / "data", platforms, clock, "https://qg.example")
    connection = controller.store.add_connection("forge", "forgejo", "https://git", "tok", "")
    controller.set_rules(Rules(connection, "acme/house-rules", "v1", "1" * 40, "https://r.git"))
    controller.store.add_repository(connection, "acme/app", "main", webhook_secret="s")
    platform = platforms("forgejo", "", "acme/app")
    platform.refs["main"] = MAIN
    yield World(controller, Runs(controller), clock)
    controller.close()


async def test_checks_without_a_baseline_wait_for_one_full_run(world: World) -> None:
    one = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    two = await world.runs.request(world.repository(), "check", "2" * 40, branch="other")
    assert one.state is RunState.WAITING
    assert two.state is RunState.WAITING
    [full] = world.full_runs()
    assert (full.sha, full.branch, full.state) == (MAIN, "main", RunState.QUEUED)
    assert one.waiting_for == full.id
    assert two.waiting_for == full.id
    assert world.statuses(HEAD) == [
        ("quality-guard/check", "pending", "waiting for a full scan of main")
    ]
    assert world.statuses(MAIN) == [("quality-guard/full", "pending", "queued")]
    full = await world.finish(full, result(MAIN, "f1"))
    assert full.conclusion == "pass"
    assert world.store.baseline(world.repository().id, "main") == Baseline(
        MAIN, "1" * 40, full.id, frozenset({"f1"})
    )
    assert world.fresh(one).state is RunState.QUEUED
    assert world.fresh(two).state is RunState.QUEUED


async def test_checks_fail_when_the_full_run_they_wait_for_fails(world: World) -> None:
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    [full] = world.full_runs()
    await world.finish(full, Completion(ok=False, error="ruff: timed out"))
    check = world.fresh(check)
    assert check.state is RunState.ERROR
    assert "ruff: timed out" in check.error
    assert world.statuses(HEAD)[-1][:2] == ("quality-guard/check", "error")


async def test_a_check_fails_on_new_findings_only(world: World) -> None:
    await world.baseline("old")
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    assert check.state is RunState.QUEUED
    check = await world.finish(check, result(HEAD, "old", "new"))
    assert (check.state, check.conclusion) == (RunState.DONE, "fail")
    assert check.summary == "1 new finding (1 known)"
    assert world.statuses(HEAD)[-1] == ("quality-guard/check", "failure", "1 new finding (1 known)")
    fixed = await world.runs.request(world.repository(), "check", "3" * 40, branch="topic")
    fixed = await world.finish(fixed, result("3" * 40, "old"))
    assert fixed.conclusion == "pass"
    assert world.statuses("3" * 40)[-1][1:] == ("success", "no new findings (1 known)")


async def test_a_repository_that_does_not_compare_needs_no_baseline(world: World) -> None:
    world.store.update_repository(world.repository().id, gate="all-clean")
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    assert check.state is RunState.QUEUED
    assert world.full_runs() == []
    check = await world.finish(check, result(HEAD, "a"))
    assert check.conclusion == "fail"


async def test_a_new_commit_of_a_pull_request_supersedes_its_older_checks(world: World) -> None:
    await world.baseline()
    first = await world.runs.request(world.repository(), "check", HEAD, pr=7, titles=("feat: x",))
    second = await world.runs.request(
        world.repository(), "check", "4" * 40, pr=7, titles=("feat: x",)
    )
    assert world.fresh(first).state is RunState.SUPERSEDED
    assert second.state is RunState.QUEUED
    assert second.fetch_ref == "refs/pull/7/head"


async def test_the_same_request_twice_is_one_run(world: World) -> None:
    await world.baseline()
    repository = world.repository()
    one = await world.runs.request(repository, "check", HEAD, pr=7, titles=("feat: x",))
    again = await world.runs.request(repository, "check", HEAD, pr=7, titles=("feat: x",))
    push = await world.runs.request(repository, "check", HEAD, branch="topic")
    assert one.id == again.id == push.id
    assert len(world.statuses(HEAD)) == 1


async def test_a_pull_request_after_the_push_adds_its_title_to_the_same_run(
    world: World,
) -> None:
    await world.baseline()
    repository = world.repository()
    push = await world.runs.request(repository, "check", HEAD, branch="topic")
    request = await world.runs.request(repository, "check", HEAD, pr=7, titles=("feat: x",))
    assert request.id == push.id
    assert request.titles == ("feat: x",)
    assert request.pr == 7


async def test_a_title_edited_while_the_check_runs_starts_a_new_one(world: World) -> None:
    await world.baseline()
    repository = world.repository()
    first = await world.runs.request(repository, "check", HEAD, pr=7, titles=("bad",))
    assert world.store.claim(world.runner) is not None
    second = await world.runs.request(repository, "check", HEAD, pr=7, titles=("feat: good",))
    assert second.id != first.id
    assert world.fresh(first).state is RunState.SUPERSEDED
    await world.runs.complete(first.id, Completion(ok=True, result=result(HEAD, "x")))
    assert world.fresh(first).state is RunState.SUPERSEDED
    assert [s for (_, s, _) in world.statuses(HEAD)] == ["pending", "pending"]


async def test_a_status_that_cannot_be_posted_is_posted_by_the_sweep(world: World) -> None:
    await world.baseline()
    world.platform.fail_statuses = 1
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    assert world.fresh(check).status_due
    assert world.statuses(HEAD) == []
    await world.runs.sweep()
    assert world.statuses(HEAD) == [("quality-guard/check", "pending", "queued")]
    assert not world.fresh(check).status_due


async def test_a_silent_runner_loses_the_run_and_the_third_time_is_an_error(
    world: World,
) -> None:
    await world.baseline()
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    for _ in range(3):
        assert world.store.claim(world.runner) is not None
        world.clock.advance(minutes=11)
        await world.runs.sweep()
    check = world.fresh(check)
    assert check.state is RunState.ERROR
    assert world.statuses(HEAD)[-1][:2] == ("quality-guard/check", "error")


@pytest.mark.parametrize(
    ("outcome", "words"),
    [
        (Completion(ok=True, result=result("9" * 40)), "scanned 9999999"),
        (Completion(ok=True), "no result"),
        (Completion(ok=False, error="clippy: crashed"), "clippy: crashed"),
        (
            Completion(ok=True, result=result(HEAD, *(f"f{i}" for i in range(MAX_FINDINGS + 1)))),
            "more than 20000 findings",
        ),
    ],
)
async def test_a_result_that_cannot_be_trusted_is_an_error(
    world: World, outcome: Completion, words: str
) -> None:
    await world.baseline()
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    check = await world.finish(check, outcome)
    assert check.state is RunState.ERROR
    assert words in check.error
    assert world.statuses(HEAD)[-1][1] == "error"


async def test_an_older_full_run_finishing_late_keeps_the_newer_baseline(world: World) -> None:
    repository = world.repository()
    old = await world.runs.request(repository, "full", "5" * 40, branch="main")
    new = await world.runs.request(repository, "full", "6" * 40, branch="main")
    old_claimed = world.store.claim(world.runner)
    new_claimed = world.store.claim(world.runner)
    assert old_claimed is not None
    assert new_claimed is not None
    await world.runs.complete(new.id, Completion(ok=True, result=result("6" * 40, "n")))
    await world.runs.complete(old.id, Completion(ok=True, result=result("5" * 40, "o")))
    baseline = world.store.baseline(repository.id, "main")
    assert baseline is not None
    assert baseline.sha == "6" * 40


async def test_new_rules_queue_a_full_run_per_watched_branch_and_move_checks(
    world: World,
) -> None:
    await world.baseline()
    world.store.update_repository(world.repository().id, watched=["main", "release"])
    world.platform.refs["release"] = "7" * 40
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    assert check.state is RunState.QUEUED
    connection = world.store.connections()[0].id
    world.controller.set_rules(Rules(connection, "acme/house-rules", "v2", "2" * 40, "u"))
    await world.runs.queue_full_all()
    fulls = [r for r in world.full_runs() if r.rules_sha == "2" * 40]
    assert sorted(r.branch for r in fulls) == ["main", "release"]
    check = world.fresh(check)
    assert check.rules_sha == "2" * 40
    assert check.state is RunState.WAITING


async def test_a_check_running_while_the_rules_change_runs_again_under_the_new_rules(
    world: World,
) -> None:
    await world.baseline()
    check = await world.runs.request(world.repository(), "check", HEAD, branch="topic")
    claimed = world.store.claim(world.runner)
    assert claimed is not None
    connection = world.store.connections()[0].id
    world.controller.set_rules(Rules(connection, "acme/house-rules", "v2", "2" * 40, "u"))
    await world.runs.queue_full_all()
    [full] = [r for r in world.full_runs() if r.rules_sha == "2" * 40]
    await world.finish(full, result(MAIN))
    await world.runs.complete(check.id, Completion(ok=True, result=result(HEAD, "x")))
    check = world.fresh(check)
    assert (check.state, check.rules_sha) == (RunState.QUEUED, "2" * 40)
    check = await world.finish(check, result(HEAD, "x"))
    assert check.state is RunState.DONE
    assert len(world.full_runs()) == 2


def test_judge_the_first_full_run_passes_and_says_what_it_recorded() -> None:
    verdict = judge(result(MAIN, "a", "b"), "full", GateSetting.NEW_FINDINGS, None)
    assert verdict == ("pass", "first full scan: 2 findings recorded")


def test_judge_touched_files_clean_looks_at_changed_files_only() -> None:
    outcome = RunResult(
        sha=HEAD,
        findings=[finding("a", "a.py"), finding("b", "b.py")],
        changed=["b.py"],
    )
    assert judge(outcome, "check", GateSetting.TOUCHED_FILES_CLEAN, None) == (
        "fail",
        "1 finding in changed files",
    )


def test_judge_keeps_the_summary_short_with_many_findings() -> None:
    many = result(HEAD, *(f"f{i}" for i in range(900)))
    conclusion, summary = judge(many, "check", GateSetting.NEW_FINDINGS, frozenset({"f1"}))
    assert conclusion == "fail"
    assert summary == "899 new findings (1 known)"
    assert len(summary) <= 140


def test_judge_warnings_never_fail() -> None:
    outcome = RunResult(sha=HEAD, findings=[finding("w", level="warning")])
    assert judge(outcome, "check", GateSetting.ALL_CLEAN, None) == ("pass", "clean")
