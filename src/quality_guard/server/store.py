"""Everything the controller remembers, in one SQLite file.

The shape follows repo-guard 568ca0f (store.py); the tables are quality-guard's own.
Secrets are sealed with the controller's key before they are written.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from quality_guard.clock import Clock, from_text, to_text, utc_now
from quality_guard.secretbox import SecretBox

SCHEMA_VERSION = 1
KEEP_RUNS = 200
MAX_ATTEMPTS = 3
MAX_LOG_CHARS = 2_000_000

Mode = Literal["check", "full"]
Conclusion = Literal["", "pass", "fail"]

_SCHEMA = """
BEGIN;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
INSERT INTO meta VALUES ('schema_version', '1');
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
CREATE TABLE connections (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
    base_url TEXT NOT NULL, secret BLOB NOT NULL, ca_pem TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL) STRICT;
CREATE TABLE repositories (
    id INTEGER PRIMARY KEY, connection_id INTEGER NOT NULL REFERENCES connections,
    full_name TEXT NOT NULL, default_branch TEXT NOT NULL, watched TEXT NOT NULL,
    gate TEXT NOT NULL DEFAULT '', overrides_from TEXT NOT NULL DEFAULT 'head',
    prepare INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
    webhook_secret BLOB NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (connection_id, full_name)) STRICT;
CREATE TABLE runners (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL, last_seen_at TEXT, version TEXT NOT NULL DEFAULT '') STRICT;
CREATE TABLE tokens (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, token_hash TEXT NOT NULL UNIQUE,
    repositories TEXT NOT NULL, modes TEXT NOT NULL, created_at TEXT NOT NULL) STRICT;
CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    repository_id INTEGER NOT NULL REFERENCES repositories ON DELETE CASCADE,
    mode TEXT NOT NULL, sha TEXT NOT NULL, base TEXT NOT NULL, branch TEXT NOT NULL,
    fetch_ref TEXT NOT NULL, pr INTEGER, titles TEXT NOT NULL, ai INTEGER NOT NULL,
    state TEXT NOT NULL, conclusion TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
    rules_sha TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, runner_id INTEGER,
    waiting_for INTEGER, status_due INTEGER NOT NULL DEFAULT 0, result TEXT,
    created_at TEXT NOT NULL, heard_at TEXT, finished_at TEXT) STRICT;
CREATE INDEX runs_state ON runs (state, id);
CREATE INDEX runs_repository ON runs (repository_id, id);
CREATE TABLE run_logs (
    run_id INTEGER PRIMARY KEY REFERENCES runs ON DELETE CASCADE,
    text TEXT NOT NULL) STRICT;
CREATE TABLE baselines (
    repository_id INTEGER NOT NULL REFERENCES repositories ON DELETE CASCADE,
    branch TEXT NOT NULL, sha TEXT NOT NULL, rules_sha TEXT NOT NULL,
    run_id INTEGER NOT NULL, fingerprints TEXT NOT NULL,
    PRIMARY KEY (repository_id, branch)) STRICT;
COMMIT;
"""


class RunState(StrEnum):
    QUEUED = "queued"
    WAITING = "waiting"  # for a full run of the target branch
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    SUPERSEDED = "superseded"


OPEN = (RunState.QUEUED, RunState.WAITING, RunState.RUNNING)

# One fixed statement per field that may be changed, so no name is ever put into SQL.
_SET_REPOSITORY = {
    "default_branch": "UPDATE repositories SET default_branch = ? WHERE id = ?",
    "watched": "UPDATE repositories SET watched = ? WHERE id = ?",
    "gate": "UPDATE repositories SET gate = ? WHERE id = ?",
    "overrides_from": "UPDATE repositories SET overrides_from = ? WHERE id = ?",
    "prepare": "UPDATE repositories SET prepare = ? WHERE id = ?",
    "enabled": "UPDATE repositories SET enabled = ? WHERE id = ?",
}
_SET_RUN = {
    "state": "UPDATE runs SET state = ? WHERE id = ?",
    "waiting_for": "UPDATE runs SET waiting_for = ? WHERE id = ?",
    "status_due": "UPDATE runs SET status_due = ? WHERE id = ?",
    "summary": "UPDATE runs SET summary = ? WHERE id = ?",
    "error": "UPDATE runs SET error = ? WHERE id = ?",
    "conclusion": "UPDATE runs SET conclusion = ? WHERE id = ?",
    "titles": "UPDATE runs SET titles = ? WHERE id = ?",
    "pr": "UPDATE runs SET pr = ? WHERE id = ?",
    "rules_sha": "UPDATE runs SET rules_sha = ? WHERE id = ?",
}


@dataclass(frozen=True)
class Connection:
    id: int
    name: str
    kind: str
    base_url: str
    ca_pem: str


@dataclass(frozen=True)
class Repository:
    id: int
    connection_id: int
    full_name: str
    default_branch: str
    watched: tuple[str, ...]
    gate: str  # "" takes the gate of the rules
    overrides_from: Literal["head", "base"]
    prepare: bool
    enabled: bool


@dataclass(frozen=True)
class RunnerRow:
    id: int
    name: str
    last_seen_at: datetime | None
    version: str


@dataclass(frozen=True)
class PipelineToken:
    id: int
    name: str
    repositories: frozenset[int]
    modes: frozenset[str]


@dataclass(frozen=True)
class NewRun:
    repository_id: int
    mode: Mode
    sha: str
    base: str
    branch: str
    fetch_ref: str
    rules_sha: str
    pr: int | None = None
    titles: tuple[str, ...] = ()
    ai: bool = True
    state: RunState = RunState.QUEUED
    waiting_for: int | None = None


@dataclass(frozen=True)
class Run:
    id: int
    repository_id: int
    mode: Mode
    sha: str
    base: str
    branch: str
    fetch_ref: str
    pr: int | None
    titles: tuple[str, ...]
    ai: bool
    state: RunState
    conclusion: Conclusion
    summary: str
    error: str
    rules_sha: str
    attempts: int
    runner_id: int | None
    waiting_for: int | None
    status_due: bool
    result: dict[str, Any] | None
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class Baseline:
    sha: str
    rules_sha: str
    run_id: int
    fingerprints: frozenset[str] = field(default_factory=frozenset)


def _moment(text: str | None) -> datetime | None:
    return from_text(text) if text else None


class Store:
    """Typed access to the database. One instance per process; not for several threads."""

    def __init__(self, path: Path | str, box: SecretBox, clock: Clock = utc_now) -> None:
        self._box = box
        self._clock = clock
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        try:
            self._migrate()
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def _now(self) -> str:
        return to_text(self._clock())

    def _migrate(self) -> None:
        tables = self._db.execute("SELECT name FROM sqlite_master WHERE name = 'meta'").fetchone()
        if tables is None:
            self._db.executescript(_SCHEMA)
        row = self._db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if int(row["value"]) != SCHEMA_VERSION:
            raise RuntimeError(
                f"the database has schema {row['value']}; this version reads {SCHEMA_VERSION}"
            )

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # --- settings -------------------------------------------------------------------

    def setting(self, key: str, default: Any = None) -> Any:
        row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return default if row is None else json.loads(row["value"])

    def set_setting(self, key: str, value: Any) -> None:
        self._db.execute(
            "INSERT INTO settings VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )

    # --- connections and repositories -----------------------------------------------

    def add_connection(self, name: str, kind: str, base_url: str, token: str, ca_pem: str) -> int:
        with self._transaction():
            cursor = self._db.execute(
                "INSERT INTO connections (name, kind, base_url, secret, ca_pem, created_at) "
                "VALUES (?, ?, ?, x'', ?, ?)",
                (name, kind, base_url, ca_pem, self._now()),
            )
            connection_id = int(cursor.lastrowid or 0)
            self._db.execute(
                "UPDATE connections SET secret = ? WHERE id = ?",
                (self._box.seal(token, f"connection:{connection_id}"), connection_id),
            )
        return connection_id

    def connection(self, connection_id: int) -> Connection | None:
        row = self._db.execute(
            "SELECT * FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()
        if row is None:
            return None
        return Connection(row["id"], row["name"], row["kind"], row["base_url"], row["ca_pem"])

    def connections(self) -> list[Connection]:
        rows = self._db.execute("SELECT id FROM connections ORDER BY name").fetchall()
        return [c for row in rows if (c := self.connection(row["id"]))]

    def connection_token(self, connection_id: int) -> str:
        row = self._db.execute(
            "SELECT secret FROM connections WHERE id = ?", (connection_id,)
        ).fetchone()
        return self._box.open(row["secret"], f"connection:{connection_id}")

    def add_repository(
        self,
        connection_id: int,
        full_name: str,
        default_branch: str,
        *,
        webhook_secret: str,
        watched: Sequence[str] = (),
        gate: str = "",
        overrides_from: Literal["head", "base"] = "head",
        prepare: bool = True,
    ) -> Repository:
        with self._transaction():
            cursor = self._db.execute(
                "INSERT INTO repositories (connection_id, full_name, default_branch, watched, "
                "gate, overrides_from, prepare, webhook_secret, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, x'', ?)",
                (
                    connection_id,
                    full_name,
                    default_branch,
                    json.dumps(list(watched or [default_branch])),
                    gate,
                    overrides_from,
                    int(prepare),
                    self._now(),
                ),
            )
            repository_id = int(cursor.lastrowid or 0)
            self._db.execute(
                "UPDATE repositories SET webhook_secret = ? WHERE id = ?",
                (self._box.seal(webhook_secret, f"webhook:{repository_id}"), repository_id),
            )
        found = self.repository(repository_id)
        assert found is not None
        return found

    def update_repository(self, repository_id: int, **values: Any) -> None:
        unknown = set(values) - set(_SET_REPOSITORY)
        if unknown:
            raise ValueError(f"not a repository setting: {sorted(unknown)[0]}")
        for name, value in values.items():
            stored = json.dumps(list(value)) if name == "watched" else value
            stored = int(stored) if isinstance(stored, bool) else stored
            self._db.execute(_SET_REPOSITORY[name], (stored, repository_id))

    def repository(self, repository_id: int) -> Repository | None:
        row = self._db.execute(
            "SELECT * FROM repositories WHERE id = ?", (repository_id,)
        ).fetchone()
        return None if row is None else self._repository(row)

    def repositories(self, full_name: str | None = None) -> list[Repository]:
        if full_name is None:
            rows = self._db.execute("SELECT * FROM repositories ORDER BY full_name").fetchall()
        else:
            rows = self._db.execute(
                "SELECT * FROM repositories WHERE full_name = ? ORDER BY id", (full_name,)
            ).fetchall()
        return [self._repository(row) for row in rows]

    def webhook_secret(self, repository_id: int) -> str:
        row = self._db.execute(
            "SELECT webhook_secret FROM repositories WHERE id = ?", (repository_id,)
        ).fetchone()
        return self._box.open(row["webhook_secret"], f"webhook:{repository_id}")

    @staticmethod
    def _repository(row: sqlite3.Row) -> Repository:
        return Repository(
            row["id"],
            row["connection_id"],
            row["full_name"],
            row["default_branch"],
            tuple(json.loads(row["watched"])),
            row["gate"],
            row["overrides_from"],
            bool(row["prepare"]),
            bool(row["enabled"]),
        )

    # --- runners and pipeline tokens ------------------------------------------------

    def create_runner(self, name: str, token_hash: str) -> int:
        cursor = self._db.execute(
            "INSERT INTO runners (name, token_hash, created_at) VALUES (?, ?, ?)",
            (name, token_hash, self._now()),
        )
        return int(cursor.lastrowid or 0)

    def runner_by_token(self, token_hash: str) -> RunnerRow | None:
        row = self._db.execute(
            "SELECT * FROM runners WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        return None if row is None else self._runner(row)

    def runner_seen(self, runner_id: int, version: str) -> None:
        self._db.execute(
            "UPDATE runners SET last_seen_at = ?, version = ? WHERE id = ?",
            (self._now(), version, runner_id),
        )

    def runners(self) -> list[RunnerRow]:
        rows = self._db.execute("SELECT * FROM runners ORDER BY name").fetchall()
        return [self._runner(row) for row in rows]

    def delete_runner(self, runner_id: int) -> None:
        self._db.execute("DELETE FROM runners WHERE id = ?", (runner_id,))

    @staticmethod
    def _runner(row: sqlite3.Row) -> RunnerRow:
        return RunnerRow(row["id"], row["name"], _moment(row["last_seen_at"]), row["version"])

    def create_token(
        self, name: str, token_hash: str, repositories: Sequence[int], modes: Sequence[str]
    ) -> int:
        cursor = self._db.execute(
            "INSERT INTO tokens (name, token_hash, repositories, modes, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                name,
                token_hash,
                json.dumps(sorted(repositories)),
                json.dumps(sorted(modes)),
                self._now(),
            ),
        )
        return int(cursor.lastrowid or 0)

    def token_by_hash(self, token_hash: str) -> PipelineToken | None:
        row = self._db.execute(
            "SELECT * FROM tokens WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        return None if row is None else self._token(row)

    def tokens(self) -> list[PipelineToken]:
        rows = self._db.execute("SELECT * FROM tokens ORDER BY name").fetchall()
        return [self._token(row) for row in rows]

    def delete_token(self, token_id: int) -> None:
        self._db.execute("DELETE FROM tokens WHERE id = ?", (token_id,))

    @staticmethod
    def _token(row: sqlite3.Row) -> PipelineToken:
        return PipelineToken(
            row["id"],
            row["name"],
            frozenset(json.loads(row["repositories"])),
            frozenset(json.loads(row["modes"])),
        )

    # --- runs -----------------------------------------------------------------------

    def add_run(self, new: NewRun) -> Run:
        with self._transaction():
            cursor = self._db.execute(
                "INSERT INTO runs (repository_id, mode, sha, base, branch, fetch_ref, pr, "
                "titles, ai, state, rules_sha, waiting_for, status_due, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (
                    new.repository_id,
                    new.mode,
                    new.sha,
                    new.base,
                    new.branch,
                    new.fetch_ref,
                    new.pr,
                    json.dumps(list(new.titles)),
                    int(new.ai),
                    new.state.value,
                    new.rules_sha,
                    new.waiting_for,
                    self._now(),
                ),
            )
            run_id = int(cursor.lastrowid or 0)
            self._prune(new.repository_id)
        found = self.run(run_id)
        assert found is not None
        return found

    def _prune(self, repository_id: int) -> None:
        """Keeps the newest runs, every open run and every run a baseline names."""
        self._db.execute(
            "DELETE FROM runs WHERE repository_id = ? "
            "AND state NOT IN ('queued', 'waiting', 'running') "
            "AND id NOT IN (SELECT run_id FROM baselines) "
            "AND id NOT IN (SELECT id FROM runs WHERE repository_id = ? "
            "ORDER BY id DESC LIMIT ?)",
            (repository_id, repository_id, KEEP_RUNS),
        )

    def run(self, run_id: int) -> Run | None:
        row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return None if row is None else self._run(row)

    def runs(self, repository_id: int, limit: int = 50) -> list[Run]:
        rows = self._db.execute(
            "SELECT * FROM runs WHERE repository_id = ? ORDER BY id DESC LIMIT ?",
            (repository_id, limit),
        ).fetchall()
        return [self._run(row) for row in rows]

    def runs_in(self, *states: RunState) -> list[Run]:
        rows = self._db.execute(
            "SELECT * FROM runs WHERE state IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps([state.value for state in states]),),
        ).fetchall()
        return [self._run(row) for row in rows]

    def open_runs(self, repository_id: int) -> list[Run]:
        rows = self._db.execute(
            "SELECT * FROM runs WHERE repository_id = ? "
            "AND state IN ('queued', 'waiting', 'running') ORDER BY id",
            (repository_id,),
        ).fetchall()
        return [self._run(row) for row in rows]

    def runs_with_status_due(self) -> list[Run]:
        rows = self._db.execute("SELECT * FROM runs WHERE status_due = 1 ORDER BY id").fetchall()
        return [self._run(row) for row in rows]

    def find_open_run(
        self,
        repository_id: int,
        mode: Mode,
        sha: str,
        base: str,
        *,
        rules_sha: str,
    ) -> Run | None:
        row = self._db.execute(
            "SELECT * FROM runs WHERE repository_id = ? AND mode = ? AND sha = ? AND base = ? "
            "AND rules_sha = ? AND state IN ('queued', 'waiting', 'running') "
            "ORDER BY id DESC LIMIT 1",
            (repository_id, mode, sha, base, rules_sha),
        ).fetchone()
        return None if row is None else self._run(row)

    def claim(self, runner_id: int) -> Run | None:
        with self._transaction():
            row = self._db.execute(
                "SELECT id FROM runs WHERE state = 'queued' ORDER BY id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            self._db.execute(
                "UPDATE runs SET state = 'running', runner_id = ?, attempts = attempts + 1, "
                "heard_at = ? WHERE id = ?",
                (runner_id, self._now(), row["id"]),
            )
        return self.run(row["id"])

    def update_run(self, run_id: int, **values: Any) -> None:
        unknown = set(values) - set(_SET_RUN)
        if unknown:
            raise ValueError(f"not a run field: {sorted(unknown)[0]}")
        for name, value in values.items():
            stored = int(value) if isinstance(value, bool) else value
            stored = json.dumps(list(value)) if name == "titles" else stored
            self._db.execute(_SET_RUN[name], (stored, run_id))

    def finish(
        self,
        run_id: int,
        state: RunState,
        conclusion: Conclusion,
        *,
        summary: str = "",
        result: dict[str, Any] | None = None,
        error: str = "",
    ) -> None:
        self._db.execute(
            "UPDATE runs SET state = ?, conclusion = ?, summary = ?, error = ?, result = ?, "
            "finished_at = ?, status_due = 1 WHERE id = ?",
            (
                state.value,
                conclusion,
                summary,
                error,
                None if result is None else json.dumps(result),
                self._now(),
                run_id,
            ),
        )

    def requeue_stale(self, silent_for: timedelta) -> list[Run]:
        """Runs whose runner went silent: queued again, or ``error`` after the last attempt."""
        limit = to_text(self._clock() - silent_for)
        moved = []
        with self._transaction():
            rows = self._db.execute(
                "SELECT id, attempts FROM runs WHERE state = 'running' AND heard_at < ?",
                (limit,),
            ).fetchall()
            for row in rows:
                if row["attempts"] >= MAX_ATTEMPTS:
                    self._db.execute(
                        "UPDATE runs SET state = 'error', runner_id = NULL, status_due = 1, "
                        "error = ?, finished_at = ? WHERE id = ?",
                        (
                            f"the runner went silent {row['attempts']} times",
                            self._now(),
                            row["id"],
                        ),
                    )
                else:
                    self._db.execute(
                        "UPDATE runs SET state = 'queued', runner_id = NULL WHERE id = ?",
                        (row["id"],),
                    )
                moved.append(row["id"])
        return [run for run_id in moved if (run := self.run(run_id))]

    def heard_from(self, run_id: int) -> None:
        self._db.execute("UPDATE runs SET heard_at = ? WHERE id = ?", (self._now(), run_id))

    def append_log(self, run_id: int, text: str) -> None:
        self.heard_from(run_id)
        self._db.execute(
            "INSERT INTO run_logs VALUES (?, ?) "
            "ON CONFLICT (run_id) DO UPDATE SET text = substr(text || excluded.text, -?)",
            (run_id, text[-MAX_LOG_CHARS:], MAX_LOG_CHARS),
        )

    def log(self, run_id: int) -> str:
        row = self._db.execute("SELECT text FROM run_logs WHERE run_id = ?", (run_id,)).fetchone()
        return "" if row is None else str(row["text"])

    @staticmethod
    def _run(row: sqlite3.Row) -> Run:
        return Run(
            id=row["id"],
            repository_id=row["repository_id"],
            mode=row["mode"],
            sha=row["sha"],
            base=row["base"],
            branch=row["branch"],
            fetch_ref=row["fetch_ref"],
            pr=row["pr"],
            titles=tuple(json.loads(row["titles"])),
            ai=bool(row["ai"]),
            state=RunState(row["state"]),
            conclusion=row["conclusion"],
            summary=row["summary"],
            error=row["error"],
            rules_sha=row["rules_sha"],
            attempts=row["attempts"],
            runner_id=row["runner_id"],
            waiting_for=row["waiting_for"],
            status_due=bool(row["status_due"]),
            result=None if row["result"] is None else json.loads(row["result"]),
            created_at=from_text(row["created_at"]),
            finished_at=_moment(row["finished_at"]),
        )

    # --- baselines ------------------------------------------------------------------

    def baseline(self, repository_id: int, branch: str) -> Baseline | None:
        row = self._db.execute(
            "SELECT * FROM baselines WHERE repository_id = ? AND branch = ?",
            (repository_id, branch),
        ).fetchone()
        if row is None:
            return None
        return Baseline(
            row["sha"], row["rules_sha"], row["run_id"], frozenset(json.loads(row["fingerprints"]))
        )

    def put_baseline(self, repository_id: int, branch: str, baseline: Baseline) -> None:
        """Stores the baseline unless a newer run already stored one."""
        self._db.execute(
            "INSERT INTO baselines VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (repository_id, branch) DO UPDATE SET sha = excluded.sha, "
            "rules_sha = excluded.rules_sha, run_id = excluded.run_id, "
            "fingerprints = excluded.fingerprints WHERE excluded.run_id > baselines.run_id",
            (
                repository_id,
                branch,
                baseline.sha,
                baseline.rules_sha,
                baseline.run_id,
                json.dumps(sorted(baseline.fingerprints)),
            ),
        )
