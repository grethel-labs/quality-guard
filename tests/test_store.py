from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from quality_guard.secretbox import SecretBox
from quality_guard.server.store import Baseline, NewRun, RunState, Store


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Iterator[Store]:
    opened = Store(tmp_path / "db.sqlite", SecretBox(b"k" * 32), clock)
    yield opened
    opened.close()


def repository(store: Store) -> int:
    connection = store.add_connection("forgejo", "forgejo", "https://git.example", "tok-1", "")
    return store.add_repository(connection, "o/r", "main", webhook_secret="hook-1").id


def new_run(repository_id: int, sha: str = "a" * 40, **more: Any) -> NewRun:
    base = NewRun(repository_id, "check", sha, "main", "topic", "refs/heads/topic", "r" * 40)
    return replace(base, **more)


def test_a_run_is_handed_to_one_runner_once(store: Store) -> None:
    repo = repository(store)
    first = store.add_run(new_run(repo))
    second = store.add_run(new_run(repo, "b" * 40))
    one = store.create_runner("one", "h1")
    two = store.create_runner("two", "h2")
    claimed = store.claim(one)
    assert claimed is not None
    assert claimed.id == first.id
    assert claimed.state is RunState.RUNNING
    assert claimed.attempts == 1
    other = store.claim(two)
    assert other is not None
    assert other.id == second.id
    assert store.claim(one) is None


def test_secrets_are_not_readable_in_the_database_file(store: Store, tmp_path: Path) -> None:
    repo = repository(store)
    store.close()
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("db.sqlite*"))
    assert b"tok-1" not in raw
    assert b"hook-1" not in raw
    reopened = Store(tmp_path / "db.sqlite", SecretBox(b"k" * 32))
    found = reopened.repository(repo)
    assert found is not None
    assert reopened.connection_token(found.connection_id) == "tok-1"
    assert reopened.webhook_secret(repo) == "hook-1"
    reopened.close()


def test_an_older_baseline_does_not_replace_a_newer_one(store: Store) -> None:
    repo = repository(store)
    store.put_baseline(repo, "main", Baseline("s2", "r", 7, frozenset({"x"})))
    store.put_baseline(repo, "main", Baseline("s1", "r", 5, frozenset({"y"})))
    assert store.baseline(repo, "main") == Baseline("s2", "r", 7, frozenset({"x"}))
    store.put_baseline(repo, "main", Baseline("s3", "r", 9, frozenset()))
    assert store.baseline(repo, "main") == Baseline("s3", "r", 9, frozenset())
    assert store.baseline(repo, "other") is None


def test_only_the_newest_runs_are_kept_but_never_a_baseline_run(store: Store) -> None:
    repo = repository(store)
    oldest = store.add_run(new_run(repo, "0" * 40, mode="full"))
    store.finish(oldest.id, RunState.DONE, "pass")
    store.put_baseline(repo, "main", Baseline("0" * 40, "r", oldest.id, frozenset()))
    runs = []
    for number in range(1, 205):
        run = store.add_run(new_run(repo, f"{number:040x}"))
        store.finish(run.id, RunState.DONE, "pass")
        runs.append(run)
    assert store.run(oldest.id) is not None
    assert store.run(runs[0].id) is None
    assert store.run(runs[-1].id) is not None
    assert len(store.runs(repo, limit=1000)) == 201


def test_open_runs_are_found_by_what_they_check(store: Store) -> None:
    repo = repository(store)
    run = store.add_run(new_run(repo, titles=("feat: x",)))
    found = store.find_open_run(
        repo, "check", "a" * 40, "main", titles=("feat: x",), rules_sha="r" * 40
    )
    assert found is not None
    assert found.id == run.id
    assert (
        store.find_open_run(
            repo, "check", "a" * 40, "main", titles=("feat: y",), rules_sha="r" * 40
        )
        is None
    )
    store.finish(run.id, RunState.DONE, "pass")
    assert (
        store.find_open_run(
            repo, "check", "a" * 40, "main", titles=("feat: x",), rules_sha="r" * 40
        )
        is None
    )


def test_a_silent_run_is_queued_again_and_fails_after_three_attempts(
    store: Store, clock: Clock
) -> None:
    repo = repository(store)
    run = store.add_run(new_run(repo))
    runner = store.create_runner("one", "h1")
    for attempt in range(1, 4):
        assert store.claim(runner) is not None
        clock.now += timedelta(minutes=11)
        moved = store.requeue_stale(timedelta(minutes=10))
        assert [r.id for r in moved] == [run.id]
        expected = RunState.ERROR if attempt == 3 else RunState.QUEUED
        assert moved[0].state is expected
    stopped = store.run(run.id)
    assert stopped is not None
    assert stopped.error.startswith("the runner went silent")


def test_a_heartbeat_keeps_a_run(store: Store, clock: Clock) -> None:
    repo = repository(store)
    store.add_run(new_run(repo))
    runner = store.create_runner("one", "h1")
    run = store.claim(runner)
    assert run is not None
    clock.now += timedelta(minutes=9)
    store.append_log(run.id, "line\n")
    clock.now += timedelta(minutes=9)
    assert store.requeue_stale(timedelta(minutes=10)) == []
    assert store.log(run.id) == "line\n"
