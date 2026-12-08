# quality-guard plan 1: analysis core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A command `quality-guard scan` that renders the layered house rules for a checkout, runs every applicable tool, and reports findings as SARIF with a gate result, without controller, runners or AI.

**Architecture:** Pure functions for rules (merge, render), detection, fingerprints, suppressions and the gate; one adapter per tool behind a small protocol; an async orchestrator that runs adapters in parallel through an `Executor` (local processes now, the Podman sandbox in plan 2). Tools come from one pinned tools image that CI also uses for the adapter tests.

**Tech Stack:** Python 3.13, pydantic 2, PyYAML, pytest, ruff, mypy strict, uv; Podman/Docker for the tools image.

**Spec:** `docs/superpowers/specs/2026-12-07-quality-guard-design.md`

## The plans of 0.1

The spec covers four subsystems. Each plan produces working software:

1. **Analysis core** (this plan): rules, adapters, scan, SARIF, gate, CLI.
2. **Controller and runners:** repositories, runner registration, Podman sandbox with prepare step, platforms (GitHub, GitLab, Forgejo), webhooks, REST API `/api/v1`, commit statuses, remote CLI mode, baselines per branch, rules tag handling, commit/PR title check.
3. **Repair:** autofix without AI, agent batches, hard patch checks, reviewers, merge policy, AI switch at every level.
4. **Web app, release, integration:** web app, `grethel-labs/house-rules` repository, OpsTend adapter, end-to-end against local Forgejo, signed release.

Plans 2–4 are written when the previous plan is merged.

## Global Constraints

- Python `>=3.13`; package `quality_guard`; distribution and command `quality-guard`; licence Apache-2.0.
- Conventions copied from repo-guard: `src/` layout, ruff config (line length 100, same rule selection), mypy strict over `src`, `tests`, `scripts`, pytest with `filterwarnings = error`, `[tool.uv] exclude-newer`, hatchling pinned, actions pinned by commit SHA, conventional PR titles.
- Repository content in English.
- Only the rendered rule set reaches a tool; files in the checkout such as `ruff.toml`, `.oxlintrc.json`, `biome.json` must have no effect.
- Every rule may be overridden by the repository file; every override needs a non-empty `reason`.
- One tool per job, as in spec section 6; trial tools only report into a comparison list, never into findings or the gate.
- Tool versions pinned in `tools.lock`; each scan records the versions it used.
- Results are SARIF 2.1.0; each finding has a fingerprint that survives line shifts.
- CLI exit codes: `0` pass, `1` findings fail the gate, `2` error.
- Scanner and CodeQL alerts are fixed in code, never dismissed.
- Commits end with the attribution lines the session gives.

## Review Focus

1. A repository without `.quality-guard.yaml`, or files outside every declared part: still scanned with house and language rules; the suggested kind shows in the result. Tested in Task 4.
2. Binary files, non-UTF-8 files, file names with spaces, and symlinks pointing outside the checkout: binaries and links are skipped, never followed; names with spaces reach tools intact. Tested in Task 4 and Task 8.
3. A tool that crashes, times out or prints output the adapter cannot parse: the scan reports an error (exit 2), never a clean result. Tested in Task 8.
4. A repository file with an unknown kind, an override path that does not exist, or a missing reason: a config error naming the file and the entry, exit 2. Tested in Task 3.
5. Check mode where the diff contains deleted or renamed files: deleted files are ignored, renamed files are scanned under the new name. Tested in Task 8.

---

## File Structure

```
pyproject.toml, uv.lock, LICENSE, NOTICE, README.md, AGENTS.md, CHANGELOG.md, SECURITY.md, CONTRIBUTING.md
tools.lock                          # tool name -> version, image digest
container/tools/Containerfile       # the tools image
.github/workflows/{ci,codeql,pr}.yml
src/quality_guard/
  __init__.py                       # __version__
  cli.py                            # argparse entry point
  rules/merge.py                    # merge(), apply_override()
  rules/house.py                    # HouseRules, load_house()
  rules/repofile.py                 # RepoFile, Part, Override, load_repo_file()
  rules/effective.py                # effective_rules()
  detect.py                         # language_of(), suggest_kind(), assign_parts(), list_files()
  findings.py                       # Finding, fingerprint()
  sarif.py                          # to_sarif(), parse_sarif()
  suppressions.py                   # find_suppressions()
  gate.py                           # GateSetting, GateResult, decide_gate(), load_baseline()
  execute.py                        # Executor, ProcessResult, LocalExecutor
  cache.py                          # ResultCache
  scan.py                           # ScanResult, ScanError, scan()
  adapters/base.py                  # Adapter, RunUnit, AdapterError
  adapters/registry.py              # ADAPTERS, TRIALS
  adapters/<tool>.py                # one file per tool
examples/house-rules/               # seed house standard (moves to its own repo in plan 4)
tests/
  fixtures/adapters/<tool>/         # repo/ + expect.yaml per adapter
  fixtures/sarif-2.1.0.json         # SARIF schema, vendored
  test_*.py
```

---

### Task 1: Project skeleton and repository

**Files:**
- Create: `pyproject.toml`, `src/quality_guard/__init__.py`, `src/quality_guard/cli.py`, `LICENSE`, `NOTICE`, `README.md`, `AGENTS.md`, `CHANGELOG.md`, `SECURITY.md`, `CONTRIBUTING.md`, `.gitignore`, `.github/workflows/ci.yml`, `.github/workflows/codeql.yml`, `.github/workflows/pr.yml`
- Test: `tests/test_cli.py`

**Interfaces:**
- Produces: `quality_guard.__version__ = "0.1.0.dev0"`; `cli.main(argv: list[str] | None = None) -> int`.

- [ ] **Step 1: Write the failing test**

```python
def test_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "quality-guard 0.1.0.dev0"
```

- [ ] **Step 2: Run it; expect FAIL (module missing).** `uv run pytest tests/test_cli.py -v`
- [ ] **Step 3: Create the skeleton.** pyproject from repo-guard's with name, description ("Enforces one house standard for repository structure, logic structure and code rules"), dependencies `pydantic>=2.10`, `pyyaml>=6.0`, dev group `jsonschema`, `mypy`, `pytest`, `pytest-asyncio`, `ruff`, `types-jsonschema`, `types-pyyaml`. CI `checks` job as in repo-guard (no web, sandbox or image jobs yet). CodeQL for python and actions. `pr.yml` copied from repo-guard. AGENTS.md states the global constraints above.
- [ ] **Step 4: Run** `uv sync && uv run ruff check --no-cache . && uv run ruff format --check . && uv run mypy && uv run pytest` — all pass.
- [ ] **Step 5: Commit, create the public repository `grethel-labs/quality-guard`, push `main`** (design and this plan are already in history). Check that CI is green on GitHub.

---

### Task 2: Rule merge and overrides

**Files:**
- Create: `src/quality_guard/rules/merge.py`, `src/quality_guard/rules/__init__.py`
- Test: `tests/test_merge.py`

**Interfaces:**
- Produces:
  - `merge(base: Mapping[str, Any], layer: Mapping[str, Any]) -> dict[str, Any]` — maps merge recursively, scalars and lists replace. Inputs are not mutated.
  - `@dataclass(frozen=True) Override(path: str, reason: str, value: Any = UNSET, add: tuple[Any, ...] = (), remove: tuple[Any, ...] = ())` — `path` is dot-separated, keys may contain `-`.
  - `apply_override(rules: Mapping[str, Any], override: Override) -> dict[str, Any]`
  - `class RuleError(ValueError)`

- [ ] **Step 1: Write the failing tests**

```python
def test_maps_merge_scalars_and_lists_replace():
    base = {"ruff": {"select": ["E"], "mccabe": {"max-complexity": 10}}}
    layer = {"ruff": {"select": ["F"], "mccabe": {"max-complexity": 12}}}
    assert merge(base, layer) == {"ruff": {"select": ["F"], "mccabe": {"max-complexity": 12}}}

def test_override_value():
    out = apply_override({"ruff": {"mccabe": {"max-complexity": 10}}},
                         Override("ruff.mccabe.max-complexity", "parser", value=15))
    assert out["ruff"]["mccabe"]["max-complexity"] == 15

def test_override_add_and_remove_keep_order_without_duplicates():
    rules = {"patterns": ["a.yml", "b.yml"]}
    out = apply_override(rules, Override("patterns", "cli", add=("c.yml", "a.yml"), remove=("b.yml",)))
    assert out["patterns"] == ["a.yml", "c.yml"]

def test_override_unknown_path_is_an_error():
    with pytest.raises(RuleError, match="ruff.nope"):
        apply_override({"ruff": {}}, Override("ruff.nope.deeper", "x", value=1))

def test_override_may_create_a_new_leaf_under_an_existing_map():
    assert apply_override({"ruff": {}}, Override("ruff.line-length", "x", value=120)) == {"ruff": {"line-length": 120}}

def test_inputs_are_not_mutated():
    base = {"a": {"b": [1]}}
    merge(base, {"a": {"c": 2}}); apply_override(base, Override("a.b", "x", add=(2,)))
    assert base == {"a": {"b": [1]}}
```

- [ ] **Step 2: Run; expect FAIL.** `uv run pytest tests/test_merge.py -v`
- [ ] **Step 3: Implement** in `rules/merge.py`. A path is unknown when any key before the last is missing or not a map; `add`/`remove` on a non-list is a `RuleError`.
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: merge rule layers and apply overrides`

---

### Task 3: House rules and the repository file

**Files:**
- Create: `src/quality_guard/rules/house.py`, `src/quality_guard/rules/repofile.py`, `src/quality_guard/rules/effective.py`
- Test: `tests/test_house.py`, `tests/test_repofile.py`, `tests/test_effective.py`; fixtures `tests/fixtures/house/` (a minimal house with `house.yaml`, `kinds/service.yaml`, `kinds/web-app.yaml`, `languages/python.yaml`, `patterns/python/no-bare-except.yml`, `layout/base.yaml`)

**Interfaces:**
- Consumes: `merge`, `apply_override`, `Override`, `RuleError` (Task 2).
- Produces:
  - `@dataclass(frozen=True) HouseRules(root: Path, house: dict, kinds: dict[str, dict], languages: dict[str, dict])`; `load_house(root: Path) -> HouseRules`. Rule-file references (`patterns`, `layout`) stay relative paths; they are resolved against `root` at render time.
  - pydantic models in `repofile.py`: `Part(path: str, kind: str)`, `OverrideEntry(path, reason, value?, add?, remove?)` with `to_override() -> Override`, `RepoFile(parts: list[Part] = [], override: list[OverrideEntry] = [])`.
  - `REPO_FILE = ".quality-guard.yaml"`; `load_repo_file(checkout: Path, house: HouseRules) -> RepoFile | None`.
  - `class ConfigError(Exception)` with message `"<file>: <entry>: <problem>"`.
  - `effective_rules(house: HouseRules, repo: RepoFile | None, kind: str, language: str) -> dict[str, Any]` — order house → kind → language → overrides.

- [ ] **Step 1: Write the failing tests**

```python
def test_layers_apply_in_order(house):
    rules = effective_rules(house, None, kind="service", language="python")
    assert rules["ruff"]["mccabe"]["max-complexity"] == 10   # from languages/python.yaml
    assert rules["typos"]["enabled"] is True                  # from house.yaml

def test_repo_override_wins(house, tmp_path):
    (tmp_path / ".quality-guard.yaml").write_text(
        "override:\n- path: ruff.mccabe.max-complexity\n  value: 15\n  reason: parser\n")
    repo = load_repo_file(tmp_path, house)
    assert effective_rules(house, repo, "service", "python")["ruff"]["mccabe"]["max-complexity"] == 15

@pytest.mark.parametrize(("text", "needle"), [
    ("parts:\n- path: src/\n  kind: nope\n", "parts[0]: unknown kind 'nope'"),
    ("override:\n- path: ruff.select\n  value: []\n", "override[0]: reason"),
    ("override:\n- path: ruff.select\n  value: []\n  reason: '  '\n", "override[0]: reason"),
    ("parts: 3\n", "parts"),
    ("override:\n- path: ruff.x\n  value: 1\n  add: [1]\n  reason: r\n", "override[0]: exactly one of value, add/remove"),
])
def test_bad_repo_file_names_file_and_entry(house, tmp_path, text, needle):
    (tmp_path / ".quality-guard.yaml").write_text(text)
    with pytest.raises(ConfigError, match=re.escape(".quality-guard.yaml: " ) + ".*" + re.escape(needle)):
        load_repo_file(tmp_path, house)

def test_override_on_missing_path_is_config_error(house, tmp_path):
    (tmp_path / ".quality-guard.yaml").write_text(
        "override:\n- path: ruff.nope.deeper\n  value: 1\n  reason: r\n")
    repo = load_repo_file(tmp_path, house)
    with pytest.raises(ConfigError, match=r"override\[0\]: .*ruff\.nope"):
        effective_rules(house, repo, "service", "python")

def test_no_repo_file_is_none(house, tmp_path):
    assert load_repo_file(tmp_path, house) is None

def test_unsafe_yaml_is_rejected(house, tmp_path):
    (tmp_path / ".quality-guard.yaml").write_text("parts: !!python/object/apply:os.system ['true']\n")
    with pytest.raises(ConfigError):
        load_repo_file(tmp_path, house)
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.** `yaml.safe_load` only; a YAML error becomes `ConfigError`. `RuleError` from overrides is re-raised as `ConfigError` with the entry index. Missing `kinds/<kind>.yaml` or `languages/<lang>.yaml` for a language with no house file means an empty layer, not an error.
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: load house rules and the repository file`

---

### Task 4: Files, languages and parts

**Files:**
- Create: `src/quality_guard/detect.py`
- Test: `tests/test_detect.py`

**Interfaces:**
- Consumes: `Part`, `RepoFile`, `HouseRules` (Task 3).
- Produces:
  - `list_files(checkout: Path) -> list[str]` — tracked files from `git ls-files -z`, POSIX relative paths; drops symlinks and files whose first 8 KiB contain a NUL byte.
  - `LANGUAGES: Mapping[str, str]` extension → language. Values used across the plan: `python, typescript, javascript, rust, c, shell, dockerfile, yaml, markdown, toml, json, html, css, jinja, sql, github-actions`. `.github/workflows/*.y*ml` → `github-actions`; `Dockerfile`, `Containerfile`, `*.Dockerfile` → `dockerfile`; `*.j2`, `*.jinja`, `*.jinja2`, and `*.html` under a directory named `templates` in a part that has Python files → `jinja`.
  - `language_of(path: str, head: bytes) -> str | None` — extension first, then shebang (`python`, `sh`, `bash`).
  - `suggest_kind(files: Sequence[str]) -> str` — `web-app` if `package.json` with `vite`/`react` in a part root, `library` if `pyproject.toml` without `[project.scripts]`, `cli` with it, `service` if a `Dockerfile` plus a server framework import is present, else `library`. Exact heuristics are the builder's call; the test pins the four fixture cases below.
  - `@dataclass(frozen=True) PartFiles(part: Part, suggested: bool, files: tuple[str, ...])`
  - `assign_parts(files: Sequence[str], repo: RepoFile | None) -> list[PartFiles]` — longest-prefix match; files outside every part form a part with path `""` and a suggested kind.

- [ ] **Step 1: Write the failing tests**

```python
def test_longest_prefix_wins():
    repo = RepoFile(parts=[Part(path="src/", kind="service"), Part(path="src/web/", kind="web-app")])
    out = {p.part.path: p.files for p in assign_parts(["src/a.py", "src/web/b.ts", "README.md"], repo)}
    assert out == {"src/": ("src/a.py",), "src/web/": ("src/web/b.ts",), "": ("README.md",)}

def test_without_repo_file_everything_is_one_suggested_part():
    [part] = assign_parts(["pyproject.toml", "src/x.py"], None)
    assert part.suggested and part.part.path == ""

def test_binary_and_symlink_and_spaces(git_repo):
    git_repo.write("a b.py", "x = 1\n"); git_repo.write_bytes("img.bin", b"\x00\x01")
    git_repo.symlink("link.py", "/etc/passwd"); git_repo.commit()
    assert list_files(git_repo.path) == ["a b.py"]

@pytest.mark.parametrize(("path", "head", "lang"), [
    (".github/workflows/ci.yml", b"", "github-actions"), ("x.yml", b"", "yaml"),
    ("Containerfile", b"", "dockerfile"), ("bin/tool", b"#!/usr/bin/env bash\n", "shell"),
    ("t/page.j2", b"", "jinja"), ("x.weird", b"", None)])
def test_language_of(path, head, lang):
    assert language_of(path, head) == lang

@pytest.mark.parametrize(("fixture", "kind"), [("py-cli", "cli"), ("py-lib", "library"),
                                                 ("py-service", "service"), ("vite-app", "web-app")])
def test_suggest_kind(fixture, kind):
    ...
```

`git_repo` is a fixture in `tests/conftest.py` that creates a temporary Git repository with helpers `write`, `write_bytes`, `symlink`, `commit`, `rename`, `delete`.

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** `detect.py`.
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: detect languages and assign files to parts`

---

### Task 5: Findings, fingerprints and SARIF

**Files:**
- Create: `src/quality_guard/findings.py`, `src/quality_guard/sarif.py`, `tests/fixtures/sarif-2.1.0.json` (official schema)
- Test: `tests/test_findings.py`, `tests/test_sarif.py`

**Interfaces:**
- Produces:
  - `Level = Literal["error", "warning", "note"]`
  - `@dataclass(frozen=True) Finding(tool: str, rule: str, path: str, line: int, message: str, level: Level = "error", end_line: int | None = None, fixable: bool = False, fingerprint: str = "")`
  - `fingerprint(finding: Finding, source_lines: Sequence[str], occurrence: int) -> str` — sha256 hex of `tool, rule, path, the finding's first source line with whitespace collapsed, occurrence`; `occurrence` counts equal keys earlier in the same file.
  - `with_fingerprints(findings: Iterable[Finding], read: Callable[[str], Sequence[str]]) -> list[Finding]`
  - `to_sarif(findings: Sequence[Finding], tools: Mapping[str, str]) -> dict[str, Any]` — one SARIF run per tool, `partialFingerprints["qualityGuard/v1"]`.
  - `parse_sarif(document: Mapping[str, Any], tool: str, root: Path) -> list[Finding]` — shared by adapters whose tool prints SARIF; URIs made relative to `root`; results outside `root` dropped.

- [ ] **Step 1: Write the failing tests**

```python
def test_fingerprint_survives_line_shift():
    f = Finding("ruff", "F401", "a.py", 3, "unused")
    before = ["", "", "import os  "]
    after = ["# new", "", "", "import   os"]
    assert fingerprint(f, before, 0) == fingerprint(replace(f, line=4), after, 0)

def test_fingerprint_differs_by_occurrence():
    f = Finding("ruff", "F401", "a.py", 1, "unused")
    assert fingerprint(f, ["import os"], 0) != fingerprint(f, ["import os"], 1)

def test_sarif_is_valid_and_round_trips(tmp_path):
    findings = [Finding("ruff", "F401", "src/a b.py", 3, "unused", fingerprint="ab")]
    doc = to_sarif(findings, {"ruff": "0.14.0"})
    jsonschema.validate(doc, json.loads(SCHEMA.read_text()))
    assert parse_sarif({"runs": [doc["runs"][0]]}, "ruff", tmp_path)[0].path == "src/a b.py"

def test_parse_sarif_drops_paths_outside_root(tmp_path):
    doc = sarif_with_uri("file:///etc/passwd")
    assert parse_sarif(doc, "x", tmp_path) == []
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: findings with stable fingerprints and SARIF output`

---

### Task 6: Suppressions

**Files:**
- Create: `src/quality_guard/suppressions.py`
- Test: `tests/test_suppressions.py`

**Interfaces:**
- Consumes: `Finding` (Task 5).
- Produces: `find_suppressions(path: str, text: str, language: str, allowed: Collection[str]) -> list[Finding]` with `tool="house"`, `rule="house/suppression"`. `allowed` comes from the effective rules key `house.suppressions.allow`, entries like `"ruff:E501"` or `"shellcheck:SC2086"`; an entry `"ruff:*"` allows every ruff suppression.

Markers and the tool they belong to:

| Language | Marker | Tool |
|---|---|---|
| python | `# noqa` (optionally `: CODES`) | ruff |
| python | `# type: ignore`, `# ty: ignore` | ty |
| typescript/javascript | `oxlint-disable`, `eslint-disable` | oxlint |
| typescript/javascript/css/json | `biome-ignore` | biome |
| typescript | `@ts-ignore`, `@ts-expect-error` | tsc |
| rust | `#[allow(`, `#![allow(` | clippy |
| c | `NOLINT`, `NOLINTNEXTLINE` | clang-tidy |
| shell | `# shellcheck disable=` | shellcheck |
| dockerfile | `# hadolint ignore=` | hadolint |
| markdown | `<!-- rumdl-disable`, `<!-- markdownlint-disable` | rumdl |
| yaml/github-actions | `# yamllint disable`, `# zizmor: ignore` | yamllint / zizmor |
| any | `typos: ignore`, the kingfisher ignore comment | typos / kingfisher |

- [ ] **Step 1: Write the failing tests**

```python
def test_noqa_is_a_finding():
    [f] = find_suppressions("a.py", "x = 1\nimport os  # noqa: F401\n", "python", ())
    assert (f.rule, f.line, f.tool) == ("house/suppression", 2, "house")

def test_allowed_code_passes():
    assert find_suppressions("a.py", "import os  # noqa: F401\n", "python", ("ruff:F401",)) == []

def test_wildcard_allows_tool():
    assert find_suppressions("a.sh", "# shellcheck disable=SC2086\n", "shell", ("shellcheck:*",)) == []

def test_marker_inside_string_still_counts():
    # conservative on purpose: the agent may not hide a suppression in a string either
    assert find_suppressions("a.py", "s = '# noqa'\n", "python", ())
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** with one compiled regex per language; codes parsed when the marker carries them; a marker with no codes is allowed only by a wildcard entry.
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: report inline suppressions as findings`

---

### Task 7: Gate and baseline

**Files:**
- Create: `src/quality_guard/gate.py`
- Test: `tests/test_gate.py`

**Interfaces:**
- Consumes: `Finding` (Task 5).
- Produces:
  - `class GateSetting(StrEnum): NEW_FINDINGS = "new-findings"; TOUCHED_FILES_CLEAN = "touched-files-clean"; ALL_CLEAN = "all-clean"`
  - `@dataclass(frozen=True) GateResult(passed: bool, failing: tuple[Finding, ...])`
  - `decide_gate(findings: Sequence[Finding], setting: GateSetting, changed: Collection[str] | None, baseline: Collection[str] | None) -> GateResult` — `changed=None` means full mode; `NEW_FINDINGS` without a baseline raises `ValueError("baseline required")`; only level `error` fails the gate.
  - `load_baseline(path: Path) -> frozenset[str]` — fingerprints from a SARIF file written by `to_sarif`.

- [ ] **Step 1: Write the failing tests**

```python
A = Finding("ruff", "F401", "a.py", 1, "m", fingerprint="old")
B = Finding("ruff", "F401", "b.py", 1, "m", fingerprint="new")
W = Finding("rumdl", "MD013", "c.md", 1, "m", level="warning", fingerprint="w")

def test_new_findings_ignores_baseline():
    r = decide_gate([A, B], GateSetting.NEW_FINDINGS, {"a.py", "b.py"}, {"old"})
    assert not r.passed and r.failing == (B,)

def test_touched_files_clean_fails_on_old_finding_in_touched_file():
    assert decide_gate([A], GateSetting.TOUCHED_FILES_CLEAN, {"a.py"}, None).failing == (A,)

def test_touched_files_clean_ignores_untouched():
    assert decide_gate([A], GateSetting.TOUCHED_FILES_CLEAN, {"z.py"}, None).passed

def test_all_clean():
    assert not decide_gate([A], GateSetting.ALL_CLEAN, {"z.py"}, None).passed

def test_warnings_never_fail():
    assert decide_gate([W], GateSetting.ALL_CLEAN, None, None).passed

def test_new_findings_needs_baseline():
    with pytest.raises(ValueError, match="baseline required"):
        decide_gate([A], GateSetting.NEW_FINDINGS, {"a.py"}, None)
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: gate decision and baseline`

---

### Task 8: Adapters, executor, cache and the scan orchestrator

**Files:**
- Create: `src/quality_guard/adapters/base.py`, `src/quality_guard/adapters/registry.py`, `src/quality_guard/execute.py`, `src/quality_guard/cache.py`, `src/quality_guard/scan.py`
- Test: `tests/test_scan.py` (with fake adapters and a fake executor), `tests/test_cache.py`

**Interfaces:**
- Consumes: Tasks 3–7.
- Produces:
  - `execute.py`: `@dataclass(frozen=True) ProcessResult(exit_code: int | None, stdout: str, stderr: str, timed_out: bool)`; `class Executor(Protocol): async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult`; `LocalExecutor` (asyncio subprocess, no shell, kills the process group on timeout, output capped at 10 MiB per stream).
  - `adapters/base.py`:
    - `Scope = Literal["files", "part"]`
    - `@dataclass(frozen=True) RunUnit(root: Path, part_path: str, files: tuple[str, ...], rules: Mapping[str, Any], config_dir: Path, house_root: Path)`
    - `class Adapter(Protocol)`: `name: str`; `languages: frozenset[str]` (empty = every file); `scope: Scope`; `timeout: float`; `def version_argv(self) -> list[str]`; `def applies(self, unit: RunUnit) -> bool` (default: rules section `<name>` present and not `enabled: false`, and at least one file of its languages); `def render(self, unit: RunUnit) -> None` (writes into `unit.config_dir`); `def argv(self, unit: RunUnit) -> list[str]`; `def parse(self, result: ProcessResult, unit: RunUnit) -> list[Finding]` — raises `AdapterError` on output it cannot read or an exit code that means the tool failed rather than found something.
    - `class AdapterError(Exception)`
  - `registry.py`: `ADAPTERS: tuple[Adapter, ...]`; `TRIALS: Mapping[str, str]` trial adapter name → established adapter name.
  - `cache.py`: `ResultCache(directory: Path)`, `get(key: str) -> list[Finding] | None`, `put(key: str, findings: Sequence[Finding]) -> None`; `cache_key(tool_version: str, config_hash: str, file_hash: str) -> str`. Used only for scope `files`, one entry per file.
  - `scan.py`:
    - `class Mode(StrEnum): FULL = "full"; CHECK = "check"`
    - `@dataclass(frozen=True) ScanResult(findings: tuple[Finding, ...], trial_findings: tuple[Finding, ...], overrides: tuple[OverrideEntry, ...], suggested_parts: tuple[PartFiles, ...], tools: Mapping[str, str], notes: tuple[str, ...], seconds: float)` — `notes` lists tools skipped with the reason
    - `class ScanError(Exception)` with `.problems: list[str]`
    - `async def scan(checkout: Path, house: HouseRules, mode: Mode, executor: Executor, *, changed: Collection[str] | None = None, cache: ResultCache | None = None, adapters: Sequence[Adapter] = ADAPTERS, trials: Mapping[str, str] = TRIALS, parallel: int = os.cpu_count() or 2) -> ScanResult`

Behaviour the tests pin:
- One `RunUnit` per (part, language group of the adapter); config rendered into a fresh temp dir outside the checkout.
- Check mode: `files` adapters receive only changed files that still exist; `part` adapters run on the whole part and their findings are filtered to changed paths.
- Suppression findings are added for every scanned file.
- Fingerprints are added after parsing.
- Any `AdapterError`, timeout or crash ends in `ScanError` listing every failed tool; other tools still run.
- Tool versions are read once per scan via `version_argv`.
- Trial adapters run like others, but their findings go to `trial_findings` only.

- [ ] **Step 1: Write the failing tests**

```python
async def test_tools_run_in_parallel(house, repo):  # FakeExecutor sleeps 0.2 s per call
    result = await scan(repo, house, Mode.FULL, SlowExecutor(0.2), adapters=[fake("a"), fake("b"), fake("c")], trials={})
    assert result.seconds < 0.5

async def test_failure_is_an_error_not_clean(house, repo):
    with pytest.raises(ScanError) as err:
        await scan(repo, house, Mode.FULL, FakeExecutor(timeout_for={"b"}), adapters=[fake("a"), fake("b")], trials={})
    assert err.value.problems == ["b: timed out"]

async def test_unparsable_output_is_an_error(house, repo): ...   # parse raises AdapterError -> ScanError "a: <message>"

async def test_check_mode_files_scope_gets_only_existing_changed_files(house, git_repo):
    # a.py changed, b.py deleted, c.py renamed to d.py
    adapter = recording(fake("a", scope="files"))
    await scan(git_repo.path, house, Mode.CHECK, FakeExecutor(), changed={"a.py", "b.py", "d.py"}, adapters=[adapter], trials={})
    assert adapter.seen_files == [("a.py", "d.py")]

async def test_part_scope_findings_filtered_to_changed(house, repo): ...

async def test_trial_findings_kept_apart(house, repo):
    r = await scan(repo, house, Mode.FULL, FakeExecutor(), adapters=[fake("a"), fake("t")], trials={"t": "a"})
    assert {f.tool for f in r.findings} == {"a"} and {f.tool for f in r.trial_findings} == {"t"}

async def test_cache_skips_unchanged_files(house, repo, tmp_path): ...  # second run: executor not called

async def test_config_dir_is_outside_checkout(house, repo): ...

async def test_suppressions_reported(house, repo): ...
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement** `execute.py`, `cache.py`, `adapters/base.py` (a `BaseAdapter` dataclass with the default `applies` and `version_argv`), `scan.py` with `asyncio.Semaphore(parallel)`.
- [ ] **Step 4: Run; expect PASS.**
- [ ] **Step 5: Commit** `feat: scan orchestrator with parallel adapters, cache and errors`

---

### Task 9: Tools image and the adapter test harness

**Files:**
- Create: `tools.lock`, `container/tools/Containerfile`, `scripts/tools_image.sh`, `tests/test_adapters_live.py`, `tests/adapter_harness.py`
- Modify: `.github/workflows/ci.yml` (new job `tools`), `pyproject.toml` (marker `tools`)

**Interfaces:**
- Produces:
  - `tools.lock` (TOML): `[tools.<name>] version = "...", source = "..."` for every tool in spec section 6, versions released at least two weeks before the build (same rule as `exclude-newer`).
  - Image `ghcr.io/grethel-labs/quality-guard-tools`, built from `container/tools/Containerfile` with every tool from `tools.lock`, each checksum-verified; runs as a non-root user; no network at runtime is needed.
  - Fixture convention: `tests/fixtures/adapters/<adapter>/repo/` is a small repository; `expect.yaml` lists `findings: [{rule, path, line}]` that must appear and `absent: [{rule, path}]` that must not; every fixture contains a conflicting native config file of that tool that would hide or change the expected finding if it were read.
  - `run_adapter_fixture(adapter: Adapter, fixture: Path) -> ScanResult` in `tests/adapter_harness.py`; `test_adapters_live.py` is parametrised over every directory in `tests/fixtures/adapters/` and marked `tools`.
  - Every live test also asserts: SARIF of the result validates, and every expected finding has `fixable` set as `expect.yaml` says (`fixable: true|false`, default false).

- [ ] **Step 1: Write the harness and a first fixture** for a `git-check` adapter that runs `git diff --check` (whitespace errors) — `rule: whitespace`, `path: bad.txt`, `line: 2`, conflicting config: `.gitattributes` with `whitespace=-trailing-space`. The adapter passes `-c core.attributesFile=/dev/null` and an explicit `--ws-error-highlight`; this proves the harness with the smallest tool.
- [ ] **Step 2: Run** `uv run pytest -m tools -v`; expect FAIL until the adapter exists; implement `adapters/git_check.py`; expect PASS.
- [ ] **Step 3: Write `tools.lock` and the Containerfile;** build with `scripts/tools_image.sh` (Podman with `--cgroup-manager=cgroupfs` as in repo-guard); run `<tool> --version` for every entry inside the image; record the image size in the commit message.
- [ ] **Step 4: CI job `tools`:** builds the image, runs `pytest -m tools` inside it with the checkout mounted read-only and a writable temp dir. The `checks` job runs `pytest -m "not tools"`.
- [ ] **Step 5: Commit** `build: tools image and live adapter harness`

---

### Tasks 10–14: Adapters

Every adapter task follows the same five steps, once per adapter in the task:

1. Add `tests/fixtures/adapters/<adapter>/` (repo, conflicting config, `expect.yaml` with at least one finding and one `absent`).
2. Run `pytest -m tools -k <adapter>`; expect FAIL.
3. Implement `src/quality_guard/adapters/<adapter>.py` and register it in `ADAPTERS`. Render the rules section `<adapter>` of the effective rules into the tool's native format in `unit.config_dir`; pass that file explicitly and use the tool's isolation option so discovered config files are ignored. Prefer the tool's SARIF output and `parse_sarif`; otherwise its JSON output. Map the tool's exit codes: findings vs failure.
4. Run; expect PASS. Run the non-tools suite too.
5. Commit `feat: <adapter> adapter`.

Facts the adapter must get right are listed per task; everything else is the builder's call.

### Task 10: Repository-wide adapters

| Adapter | Scope | Notes |
|---|---|---|
| `alint` | part (repo root only) | rule files from `layout` key, resolved against `house_root` |
| `ast-grep` | files | rule files from `patterns` key per language; `fixable` when a rule has `fix` |
| `typos` | files | |
| `jscpd` | part | the Rust port (`cpd`); threshold from rules; finding per duplicated block, one per location |
| `kingfisher` | files | live validation off; findings never include the secret value in `message` |
| `rumdl` | files | |
| `taplo` | files | lint and format check |
| `yamllint` | files | not for `github-actions` files' semantics, but yes for their syntax |

Extra test: kingfisher finding message does not contain the fixture's fake secret string.

### Task 11: CI and container adapters

| Adapter | Scope | Notes |
|---|---|---|
| `zizmor` | files (`github-actions`) | offline mode |
| `actionlint` | files (`github-actions`) | shellcheck integration off (shellcheck runs on its own) |
| `hadolint` | files (`dockerfile`) | |
| `shellcheck` | files (`shell`) | |

### Task 12: Python adapters

| Adapter | Scope | Notes |
|---|---|---|
| `ruff` | files | lint; `fixable` from ruff's fix availability |
| `ruff-format` | files | finding `format` per unformatted file, `fixable: true` |
| `ty` | part | uses `.venv` of the part or repo if present, else the image's Python; missing imports are findings, not errors |
| `tach` | part | config rendered from rules; a part without tach rules is skipped by `applies` |
| `vulture` | part | `min_confidence` from rules, house default 60; whitelist entries come from rules |

### Task 13: Web adapters

| Adapter | Scope | Notes |
|---|---|---|
| `oxlint` | files | |
| `biome-format` | files | format only (lint is oxlint); covers ts, js, css, json |
| `fallow` | part | unused code, cycles, boundaries, hotspots; needs no Node runtime |
| `tsc` | part | `--noEmit` with a rendered tsconfig that extends nothing from the repo; needs `node_modules` in the part, else skipped with a note in the result (plan 2 adds the prepare step) |
| `html-validate` | files (`html`) | presets from rules (`standard`, `a11y`) |

Skipped tools go to `ScanResult.notes`; the CLI prints them.

### Task 14: Rust, C, Jinja and SQL adapters

| Adapter | Scope | Notes |
|---|---|---|
| `clippy` | part (Cargo root) | `--message-format=json`, offline; lints from rules via `-W/-D` flags, not `clippy.toml` from the repo |
| `rustfmt` | files | `--check`, `--config-path` rendered |
| `clang-tidy` | files (`c`) | without `compile_commands.json`: flags from rules |
| `clang-format` | files (`c`) | `--dry-run -Werror`, style file rendered |
| `djlint` | files (`jinja`) | lint and format check, profile `jinja` |
| `sqruff` | files (`sql`) | dialect from rules |

### Task 15: Trial tools

**Files:**
- Create: adapters `shuck`, `droast`, `ryl`, `biome-html`, `djangofmt`, `ghostbuster` (or `unref` if ghostbuster cannot be pinned); fixtures as above.
- Modify: `registry.py` `TRIALS = {"shuck": "shellcheck", "droast": "hadolint", "ryl": "yamllint", "biome-html": "html-validate", "djangofmt": "djlint", "ghostbuster": "vulture"}`
- Test: `tests/test_trials.py`

**Interfaces:**
- Produces: `compare_trials(result: ScanResult, trials: Mapping[str, str]) -> list[TrialComparison]`; `@dataclass(frozen=True) TrialComparison(trial: str, established: str, both: int, only_trial: int, only_established: int)`. Matching by (path, line).

- [ ] **Step 1: failing test** `compare_trials` counts with hand-made findings: `both=1, only_trial=1, only_established=2`.
- [ ] **Step 2–4:** implement, then the six adapters per the adapter steps above; a trial whose tool is missing in the image is a note, not an error.
- [ ] **Step 5: Commit** `feat: trial tools and comparison`

---

### Task 16: The `scan` command

**Files:**
- Modify: `src/quality_guard/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `quality-guard scan PATH --house DIR [--mode full|check] [--changed-from REF] [--gate new-findings|touched-files-clean|all-clean] [--baseline FILE] [--sarif FILE] [--cache DIR] [--json]`.
  - `--mode check` requires `--changed-from`; changed files from `git diff --name-only --find-renames REF...HEAD` plus uncommitted changes.
  - Gate setting: flag, else effective rules key `house.gate`, else `new-findings`; `new-findings` without `--baseline` exits 2 with "baseline required".
  - Output: a short human summary (counts per tool, overrides with reasons, suggested parts, notes, trial comparison, seconds); `--json` prints the same as one JSON object.
  - Exit 0/1/2 as in Global Constraints.

- [ ] **Step 1: failing tests** (with a fake adapter set injected through a module-level hook used only by tests): exit 0 clean; exit 1 with an error finding under `all-clean`; exit 2 on `ScanError`; exit 2 on `ConfigError` with message `.quality-guard.yaml: override[0]: reason ...`; exit 2 for `new-findings` without baseline; `--sarif` file validates.
- [ ] **Step 2–4:** implement; run; pass.
- [ ] **Step 5: Commit** `feat: scan command`

---

### Task 17: Seed house standard and dogfood

**Files:**
- Create: `examples/house-rules/` (house.yaml, kinds for `service`, `web-app`, `library`, `cli`, `infra`, `docs`; languages for every language in Task 4; `patterns/python/*.yml` and `patterns/typescript/*.yml` with at least five rules each; `layout/base.yaml` requiring README.md, LICENSE, CHANGELOG.md, SECURITY.md, AGENTS.md, `.github/workflows/ci.yml`, lower-case kebab or snake names per language)
- Create: `.quality-guard.yaml` in this repository
- Modify: `README.md` (what it does, how to run a scan, what was tried live)

- [ ] **Step 1:** Derive the seed from opstend and repo-guard: a rule goes in strict when both repositories already comply, otherwise as `warning`.
- [ ] **Step 2:** Run `quality-guard scan . --house examples/house-rules --mode full --gate all-clean` inside the tools image on this repository; fix every finding in code, no overrides except with a real reason.
- [ ] **Step 3:** Run the same in full mode, read-only, on clones of `repo-guard` and `opstend`; record per tool: findings, errors, seconds; record the check-mode time for a one-file change in `opstend` (spec goal: under 60 s on a warm runner). Nothing is pushed to those repositories.
- [ ] **Step 4:** README status table: tried live / not tried, with the numbers from Step 3.
- [ ] **Step 5: Commit** `docs: seed house standard and first live results`; push; CI green.
