# quality-guard plan 2: controller and runners

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A central controller that scans pull requests and watched branches on any number of runners, in a sandbox, and reports through commit statuses, a REST API and the CLI.

**Architecture:** FastAPI and SQLite hold repositories, runs and baselines and never touch repository code. Runners claim runs, clone with a hardened Git, and drive plan 1's `scan()` on the runner host while every tool process runs inside a Podman container without network.

**Tech Stack:** Python 3.13, FastAPI, uvicorn, httpx, cryptography, SQLite, Podman; pytest, ruff, mypy strict.

**Spec:** `docs/superpowers/specs/2026-12-07-quality-guard-design.md` (sections 8, 9, 10, 12)

## Global Constraints

- Reuse from repo-guard (`grethel-labs/repo-guard`, commit `568ca0f`) is copied, not imported; each copied module's docstring names that origin. Tests of a copied module are copied with it.
- The controller never clones or runs repository code. Credentials reach a runner only inside one order and never a sandbox, a log line or an error text.
- A missing proof is a failure: a run that could not finish ends `error`, never `pass`.
- Results are per commit SHA. A result for another SHA than ordered is refused.
- All endpoints are `async def`; SQLite is used from one thread.
- Gate values: `new-findings` (default), `touched-files-clean`, `all-clean`. CLI exit codes: 0 pass, 1 fail, 2 error.
- API under `/api/v1`, described by `docs/openapi.json`; commit status contexts `quality-guard/check` and `quality-guard/full`.
- No suppression comments. The repository's own `all-clean` scan stays passing. English, short, plain.
- Before every commit: `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest`.

## Decisions taken here (change any before execution)

1. A pull request's check reads `.quality-guard.yaml` from its head and adds a warning `house/override-changed`; a repository can be set to read it from the base instead (`overrides_from`).
2. A push to a branch that is not watched starts a check against the default branch.
3. A full run's baseline is stored whatever its conclusion. With `new-findings` the first full run passes.
4. Setup is by API with one admin token; users, login and web pages come with the web app (plan 4).
5. Controller and runner run from source here. Container images for them, and publishing the tools image, come with the release (plan 4).
6. `ai` is accepted and stored by the API; nothing uses it before plan 3.

## Review Focus

1. The same webhook delivered twice, or push and pull request for one commit: one run, one status. (Task 6)
2. A runner dies mid-run: the run is queued again; after 3 attempts it is `error` with an `error` status. (Task 6)
3. An older full run finishes after a newer one: the newer baseline stays. (Task 6)
4. A pull request from a fork contains a symlink to a host file: nothing outside the checkout is read. (Task 9)
5. Hundreds of findings: the status description stays within 140 characters and the result within its size limit, else `error`. (Task 6)

## Files

```
src/quality_guard/
  commits.py            title rules
  wire.py               what controller and runner say to each other
  clock.py, secretbox.py              copied
  platforms/            base, github, gitlab, forgejo, factory (copied, trimmed)
  server/store.py       SQLite
  server/runs.py        run lifecycle, gate, baselines, statuses
  server/app.py, auth.py, admin_api.py, runs_api.py, runner_api.py, webhooks.py, tls.py
  runner/git.py, client.py, main.py   copied, adapted
  runner/sandbox.py     tool processes in Podman
  runner/prepare.py     dependencies through the proxy
  runner/proxy.py       copied
  runner/job.py         one order from clone to result
  remote.py             CLI against a server
sandbox/relay.c         copied
scripts/e2e.py, export_openapi.py
```

---

### Task 1: Title and override checks

**Files:** Create `src/quality_guard/commits.py`, `tests/test_commits.py`; modify `scan.py`, `cli.py`, `rules/guard.py`, `examples/house-rules/house.yaml`.

**Interfaces — Produces:**
`check_titles(titles: Sequence[str], rules: Mapping[str, Any]) -> list[Finding]`; `scan(..., titles: Sequence[str] = ())`.
Rules: `house.commit-titles.types` (list; absent means no check). Finding: tool `house`, rule `house/commit-title`, path `""`, message quotes the title.

- [ ] Write failing tests:

```python
RULES = {"house": {"commit-titles": {"types": ["feat", "fix"]}}}

def test_titles():
    bad = ["update stuff", "feature: x", "feat:x", "feat: "]
    assert [f.rule for f in check_titles(bad, RULES)] == ["house/commit-title"] * 4
    good = ["feat: add x", "fix(api)!: y", "Merge branch 'main' into x", 'Revert "feat: x"']
    assert check_titles(good, RULES) == []
    assert check_titles(["whatever"], {}) == []
```
  plus: a scan in check mode with `changed={".quality-guard.yaml"}` yields one `house/override-changed` finding of level `warning`; `commit-titles` in a repository override is accepted; the CLI with `--changed-from REF` fails the gate on a bad commit subject in `REF..HEAD`.
- [ ] Run `uv run pytest tests/test_commits.py` — FAIL (module missing).
- [ ] Implement. Add `commit-titles` types `feat fix perf security refactor docs test build ci chore` to the seed.
- [ ] Run all checks — PASS. Commit `feat: check commit titles and changed overrides`.

### Task 2: Scan with a given file list, scratch folder and isolated executor

**Files:** Modify `detect.py`, `scan.py`, `adapters/base.py`, `adapters/clippy.py`, `execute.py`; test `tests/test_scan_embedding.py`.

**Interfaces — Produces:**
- `sort_files(root: Path, tracked: Sequence[str]) -> Listing` (`split_files` calls it).
- `scan(..., tracked: Sequence[str] | None = None, scratch: Path | None = None, isolated: Callable[[], AbstractAsyncContextManager[Executor]] | None = None)`. With `tracked`, no Git is run. With `scratch`, every temporary folder is created below it. With `isolated`, an adapter with `runs_code = True` gets a fresh executor per unit, after all others finished.
- `BaseAdapter.runs_code: bool = False`; true for clippy (and any adapter that builds or imports repository code).
- `LocalExecutor(max_output=..., passed_on=_PASSED_ON)`.

- [ ] Failing tests: a folder without `.git` scans with `tracked=[...]`; a tracked symlink to `/etc/hostname` is in no unit and no finding; all `cwd` values a fake executor receives for tool runs are below `scratch` or the checkout; with two fake adapters the `runs_code` one is run by the isolated executor and the other is not.
- [ ] Run — FAIL. Implement. Run all checks — PASS. Commit `feat: let a caller supply files, scratch folder and sandbox`.

### Task 3: Store

**Files:** Create `clock.py`, `secretbox.py` (copied), `server/store.py`, `tests/test_store.py`, `tests/test_secretbox.py`; add dependencies `fastapi`, `uvicorn`, `httpx`, `cryptography`.

**Interfaces — Produces** (`Store(path: Path, clock: Clock = utc_now)`):
- Tables: settings, connections, repositories, runners, tokens, runs, run_logs, baselines.
- `Repository(id, connection_id, full_name, default_branch, watched: tuple[str,...], gate: str, overrides_from: Literal["head","base"], prepare: bool, enabled: bool)`; webhook and platform secrets sealed with `SecretBox`.
- `Run(id, repository_id, mode: Literal["check","full"], sha, base, branch, fetch_ref, pr: int | None, titles: tuple[str,...], ai: bool, state: RunState, conclusion: Literal["","pass","fail"], summary, rules_sha, attempts, runner_id, result: dict | None, created_at, finished_at)`.
- `RunState`: `queued waiting running done error superseded`.
- `add_run(NewRun) -> Run`, `find_open_run(repository_id, mode, sha, base, titles, rules_sha) -> Run | None`, `claim(runner_id) -> Run | None` (oldest queued), `finish(run_id, ...)`, `requeue_stale(silent_for: timedelta) -> list[Run]`.
- `baseline(repository_id, branch) -> Baseline | None`; `Baseline(sha, rules_sha, run_id, fingerprints: frozenset[str])`; `put_baseline(repository_id, branch, Baseline)` ignores a `run_id` lower than the stored one.

- [ ] Failing tests: claim hands each run to one runner once; secrets are not readable in the database file; `put_baseline` with an older `run_id` changes nothing; only the newest 200 runs of a repository are kept, a run named by a baseline always.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: controller store`.

### Task 4: Platforms

**Files:** Create `platforms/{base,github,gitlab,forgejo,factory}.py` and their tests (copied with `tests/fake_http.py`).

**Interfaces — Produces:** `Platform` with `repository()`, `credential()`, `aclose()`, `resolve(ref: str) -> str` (tag, branch or SHA to full SHA), `pull_request(number) -> PullRequest` (adds `base_sha`), `set_status(sha: str, context: str, state: Literal["pending","success","failure","error"], description: str, url: str) -> None`, `head_ref(number: int) -> str` (`refs/pull/N/head`; GitLab `refs/merge-requests/N/head`). Everything else of repo-guard's protocol is removed.

- [ ] Failing tests per platform against `fake_http`: `resolve` of an annotated tag returns the commit; `set_status` posts to `statuses` with the platform's own state names (GitLab `failed`, error as `failed`); a description over 140 characters is cut.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: platform clients with commit statuses`.

### Task 5: Application, admin API and rules tag

**Files:** Create `server/{app,auth,admin_api,tls}.py`, `tests/test_admin_api.py`.

**Interfaces — Produces:**
- `create_app(data: Path, platforms: PlatformFactory = build_platform, clock: Clock = utc_now) -> FastAPI`; first start writes `data/admin-token` (mode 0600).
- Admin routes under `/api/v1/admin`: `connections`, `repositories`, `runners` (POST returns the token once), `tokens` (`{name, repositories: [full_name], modes: ["check","full"]}`), `rules` (`PUT {connection, repository, ref}`).
- `PUT rules` resolves `ref` to `rules_sha` through the platform; when the SHA changed, it calls `runs.queue_full_all()` (Task 6; a stub list until then).
- `require_admin`, `require_runner`, `require_pipeline(scope)` dependencies; tokens stored hashed.

- [ ] Failing tests: no token → 401; runner token on an admin route → 403; secrets never appear in any response; an unknown rules ref → 422 with the platform's message.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: admin API`.

### Task 6: Run lifecycle

**Files:** Create `wire.py`, `server/runs.py`, `tests/test_runs.py`.

**Interfaces — Produces:**
- `wire`: `RepositoryRef`, `GitCredential`, `RulesRef(clone_url, sha, credential, ca_pem)`, `Order(run_id, repository, credential, rules, mode, sha, base, fetch_ref, titles, overrides_from, prepare)`, `FindingWire` (fields of `Finding`), `RunResult(sha, base_sha, changed: list[str] | None, findings, trial_findings, tools, notes, overrides, gate: str, seconds)`, `Completion(ok, error, result: RunResult | None)`. All `extra="forbid"`.
- `Runs(store, platforms, public_url)`: `request(repository, mode, sha, base="", branch="", fetch_ref="", pr=None, titles=(), ai=True) -> Run`, `order(run) -> Order`, `complete(run, completion)`, `sweep()`, `queue_full_all()`.
- Pure `judge(result: RunResult, mode, gate_setting, baseline: frozenset[str] | None) -> tuple[Literal["pass","fail"], str]` using `decide_gate`. Gate precedence: repository setting, else `result.gate`, else `new-findings`. Full run with `new-findings` and no baseline → `pass`.

Behaviour:
- A check with gate `new-findings` and no baseline for its target branch made with the current `rules_sha` is `waiting`; a full run of that branch is queued (once). When it finishes, waiting checks become `queued`; when it ends `error`, they end `error`.
- A new check of a pull request supersedes its older queued or waiting checks.
- Statuses: `pending` when requested, then `success`/`failure`/`error`; summary like `3 new findings (780 known)`, at most 140 characters. A status that cannot be posted is retried by `sweep()`.
- `sweep()` requeues runs silent for 10 minutes, at most 3 attempts.
- A result over 20 000 findings or with another `sha` ends `error`.

- [ ] Failing tests, one per behaviour line above, plus Review Focus 1, 2, 3 and 5.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: run lifecycle, baselines and statuses`.

### Task 7: Pipeline API

**Files:** Create `server/runs_api.py`, `scripts/export_openapi.py`, `docs/openapi.json`, `docs/api.md`, `tests/test_runs_api.py`, `tests/test_openapi.py`.

**Interfaces — Produces:** `POST /api/v1/runs {repo, sha | ref, mode, base?, ai?}` → `201 {id, state}` (`200` for an existing open run); `GET /api/v1/runs/{id}` → `{id, repo, mode, sha, base, state, conclusion, summary, findings: {total, failing}, notes}`; `GET /api/v1/runs/{id}/sarif` → SARIF 2.1.0 through `to_sarif`, `409` before the run is `done`. `base` defaults to the default branch.

- [ ] Failing tests: a token for repository A gets 404 for repository B and its runs; a `check`-only token asking for `full` gets 403; neither `sha` nor `ref` → 422; the SARIF validates against the schema used in plan 1's tests; `docs/openapi.json` equals the export.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: pipeline API`.

### Task 8: Webhooks

**Files:** Create `server/webhooks.py`, `tests/test_webhooks.py`, `tests/fixtures/webhooks/*.json`.

**Interfaces:** `POST /api/v1/webhooks/{repository_id}`; consumes `Runs.request`, `Platform.head_ref`.
GitHub: `X-Hub-Signature-256`; Forgejo/Gitea: `X-Forgejo-Signature` or `X-Gitea-Signature` (HMAC-SHA256 hex); GitLab: `X-Gitlab-Token`. Pull request opened, updated, reopened, title edited → check with the PR title. Push to a watched branch → full. Push elsewhere → check against the default branch. Branch deletion, tags, closed pull requests and other events → `204`.

- [ ] Failing tests per platform with recorded payload shapes: right signature starts the right run; wrong or missing signature → 401 and no run; each ignored event → 204 and no run; a body over 5 MB → 413.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: webhooks for GitHub, GitLab and Forgejo`.

### Task 9: Runner protocol and Git

**Files:** Create `server/runner_api.py`, `runner/{git,client,main}.py`, tests `test_runner_api.py`, `test_git.py` (with copied `tests/git_server.py`), `test_runner.py`.

**Interfaces — Produces:**
- `/runner/v1/claim` (204 when empty), `/runner/v1/runs/{id}/log`, `/runner/v1/runs/{id}/complete`; only the holding runner (else 409).
- `Git.checkout(fetch_ref: str, sha: str) -> None` (full history of the commit, fails when the SHA is not there), `Git.tracked() -> list[str]`, `Git.changed(base: str) -> tuple[str, list[str]]` (merge-base SHA, names, `--no-renames`), `Git.titles(base_sha: str) -> list[str]`, `Git.file(sha, path) -> bytes | None`. Git data lives outside the tree; hooks, system and user config are off.
- `Runner(client, work: Path, execute: Callable[[Order, Path, LogSink], Awaitable[RunResult]]).run_forever()`; log lines are redacted of the order's tokens; the work folder of a run is removed afterwards.

- [ ] Failing tests: checkout of a fork's PR ref; a SHA not on the ref raises; no `.git` in the tree; `changed` lists a deleted and a renamed file under both names; a token printed by the job never reaches the server; Review Focus 4 through `Git.tracked` + `sort_files`.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: runner protocol and hardened Git`.

### Task 10: Sandbox

**Files:** Create `runner/sandbox.py`, `tests/test_sandbox.py`, `tests/test_sandbox_podman.py` (marker `podman`).

**Interfaces — Produces:** `Sandbox(image: str, mounts: Sequence[Mount], env: Mapping[str,str], limits: Limits, podman: str = "podman")`, an async context manager that is an `Executor`; `Mount(source: Path, writable: bool = False)` mounted at the same path.
Container: `--network=none --cap-drop=all --security-opt=no-new-privileges --userns=keep-id --read-only --tmpfs=/tmp --pids-limit --cpus [--memory]`, entry `sleep infinity`. A command runs as `podman exec --workdir <cwd> <name> timeout -k 5 <seconds> <argv>`; exit 124 → `timed_out`. Environment `HOME=/tmp`, `CARGO_TARGET_DIR=/tmp/target`.

- [ ] Failing tests (fake `podman` script records arguments): the flags above; no runner environment variable is passed; a failed start raises `SandboxError`; the container is removed on exit and on error.
- [ ] Podman tests: a command cannot reach the network, cannot write the checkout or the scratch folder, reads a `0700` scratch folder, and a `sleep 60` with timeout 1 is `timed_out`.
- [ ] Run — FAIL. Implement. `uv run pytest -m podman` here and all checks — PASS. Commit `feat: run tools in a Podman sandbox`.

### Task 11: One run on a runner

**Files:** Create `runner/job.py`, `tests/test_job.py`, `tests/test_job_podman.py`.

**Interfaces:** `execute(order: Order, work: Path, log: LogSink, tools: ToolsConfig) -> RunResult`; `ToolsConfig(image, limits, cache: Path, parallel)`. Consumes `Git`, `scan`, `Sandbox`.
Steps: check out the repository and the rules at `order.rules.sha`; for `overrides_from="base"` replace `.quality-guard.yaml` by the base's (or remove it); changed files and titles (PR title plus commit subjects) for a check; scan with `tracked`, `scratch`, one shared sandbox (checkout, rules, scratch read-only) and a new sandbox per `isolated` unit; cache below `tools.cache/<repository>`; `gate` from the effective `house.gate`. A `ScanError` becomes `Completion(ok=False, error=...)`.

- [ ] Failing tests with a fake executor: a check reports only changed files; base overrides apply when configured; a scan error is not a result; the rules come from the rules checkout even when the repository carries its own `house.yaml`.
- [ ] Podman test with the tools image: the `shell` fixture of plan 1 yields its known findings through the sandbox, and every plan 1 live adapter test passes with `Sandbox` as executor (parametrise the existing executor fixture). A tool that must write to its configuration folder gets a ledger ruling.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: run a scan for an order`.

### Task 12: Dependencies for type checkers

**Files:** Create `runner/prepare.py`, `runner/proxy.py` (copied with `test_proxy.py`), `sandbox/relay.c` (copied), `tests/test_prepare.py`, `tests/test_prepare_podman.py`; modify `container/tools/Containerfile` (relay built to `/opt/tools/bin/relay`, `uv` in `tools.lock`, `npm` from the node stage), `runner/job.py`.

**Interfaces — Produces:** `plan_steps(tree: Path, tracked: Sequence[str]) -> list[Step]`; `Step(folder, argv, env, key)`. `prepare(steps, tree, cache: Path, tools) -> Prepared(env: Mapping[str,str], mounts, notes)`.
Commands, none of which runs repository or package code: `uv.lock` → `uv sync --frozen --no-install-project --no-build --no-config`; `requirements.txt` alone → `uv pip install --only-binary :all:` into a new venv; `package-lock.json` → `npm ci --ignore-scripts --no-audit --no-fund --git=/usr/bin/git`; `Cargo.lock` → `cargo fetch --locked --manifest-path`, started outside the repository.
Network: only the proxy socket, hosts `pypi.org files.pythonhosted.org registry.npmjs.org index.crates.io static.crates.io crates.io`.
Cache key: lock file, manifest and package-manager config files, per repository. A failed step ends the run `error`. Analysis containers mount the result read-only (`VIRTUAL_ENV`, `CARGO_HOME`, `node_modules` in the tree).

- [ ] Failing tests: the steps for each lock file; a changed `.npmrc` changes the key; no step without a lock file.
- [ ] Podman test (needs network, marker `podman` and `network`): a fixture with one Python and one npm dependency has them installed, `ty` and `tsc` report no unresolved import, and a host off the list is refused.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: install dependencies for analysis through a proxy`.

### Task 13: Command line

**Files:** Create `remote.py`, `tests/test_remote.py`; modify `cli.py`.

**Interfaces — Produces:**
`quality-guard server --data DIR --public-url URL [--listen HOST:PORT] [--cert FILE --key FILE]` (self-signed certificate as repo-guard);
`quality-guard runner --server URL --token-file FILE --work DIR [--tools-image REF] [--ca FILE]`;
`quality-guard check|full --server URL --repo R --sha S [--base B] [--wait] [--no-ai] [--sarif FILE] [--ca FILE]`, token from `QUALITY_GUARD_TOKEN`. `full` takes the same flags as `check`.

- [ ] Failing tests against the app in a test server: exit 0, 1 and 2 for pass, fail and error run; without `--wait` it prints the id and exits 0; no token → exit 2; the token appears in no output.
- [ ] Run — FAIL. Implement. All checks — PASS. Commit `feat: server, runner and remote commands`.

### Task 14: End to end, CI and documentation

**Files:** Create `scripts/e2e.py`, `docs/operations.md`; modify `README.md`, `.github/workflows/ci.yml`.

- [ ] `scripts/e2e.py` starts Forgejo in Podman (image pinned by digest), the server and one runner, sets up rules, a repository with webhook and a pipeline token, then checks in order: first full run stores a baseline; a pull request with a new violation gets `quality-guard/check` = failure; fixing it gets success; a bad PR title fails; merging starts a full run; `quality-guard check --wait` returns 0.
- [ ] Run it. Expected: every step reported passed. Record the check's duration.
- [ ] Time a check of a copy of opstend through the sandbox, cold and warm. Record both numbers; the goal is 60 s warm.
- [ ] CI job `sandbox` runs `pytest -m "podman and not network"` on `ubuntu-24.04`.
- [ ] README and operations: what runs, how to set up, what was tried and what was not (GitHub and GitLab only against fakes). Commit `docs: operating the controller; end-to-end run`.
