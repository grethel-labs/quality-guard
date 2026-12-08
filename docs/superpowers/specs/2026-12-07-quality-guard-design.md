# quality-guard: design

Status: approved by the owner, 2026-12-07.
Working name: **quality-guard** (the owner may rename it).

## 1. Intent

The owner wants repositories that improve themselves and stay uniform.
quality-guard enforces one house standard for repository structure, logic
structure and code rules across every language in a repository. It does this
with strict but fast pipelines. After a merge on a watched branch, an
instructed AI agent fixes what the pipeline found, tests the fix, opens a pull
request and merges it when the policy and the evidence allow.

It is a separate application next to repo-guard. repo-guard keeps dependencies
and known vulnerabilities; quality-guard keeps code and structure quality.

## 2. Goals

1. One house standard, layered: house → code kind → language → repository.
   Every rule can be overridden by a repository.
2. Only the rendered, merged rule set reaches the tools. A repository's own
   tool configuration files are ignored by quality-guard.
3. Cover everything listed in section 6 with fast tools, Rust-based where a
   mature one exists.
4. Two pipeline modes: a fast **check** gate for pull requests and pushes, and
   a **full** scan after each merge on a watched branch.
5. A **repair** step that fixes findings and proposes them as pull requests,
   merged by policy.
6. Every pipeline can run without AI: globally, per repository and per run.
7. Controller and runners as in repo-guard: any number of runners registered
   in the controller.
8. Callable from any CI pipeline through standard interfaces: webhooks,
   a versioned REST API, SARIF 2.1.0, commit statuses, and a CLI whose exit
   code is the result.
9. Platforms: GitHub, GitLab, Forgejo/Gitea.
10. An OpsTend adapter draft, as repo-guard has.

## 3. Non-goals

- Dependency updates and known vulnerabilities (repo-guard does this).
- Security analysis beyond secrets and CI workflow security (CodeQL does this).
- Languages not in the owner's repositories in 0.1: Go, Java, Kotlin, C#, PHP.
  The adapter interface must make adding them a contained change.
- Trend dashboards, IDE plugins, hosted service.

## 4. Anti-goals (failure even if it works)

- A slow gate. Developers stop waiting for it.
- An agent that makes findings disappear instead of fixing them: editing the
  override file, adding suppression comments, deleting or weakening tests.
- Duplicate findings from overlapping tools, so the agent fixes one thing twice.
- Rules that live only in prose. Each rule must be a tool setting or a rule file.

## 5. Constraints

- Same conventions as repo-guard and opstend: Python 3.13, FastAPI, SQLite,
  React web app, Podman sandbox, English repository content, Apache-2.0,
  CI with ruff/mypy/pytest, CodeQL, conventional PR titles, signed releases
  with SBOM and provenance.
- Scanner and CodeQL alerts are fixed in code, never dismissed.
- Foreign code runs only inside the sandbox (`--network=none`, allowlist proxy
  as the only way out). Keys and decisions stay on the controller.
- Models are reached through an OpenAI-compatible endpoint (the owner's AI
  gateway) or an Anthropic key, as in repo-guard.
- Tool versions are pinned; a run records the versions it used.

## 6. Coverage: one tool per job

| Job | Tool | Notes |
|---|---|---|
| Repository layout, required files, file and folder names | own check in the core | planned with alint; its source could not be inspected, so it is not used |
| House patterns (good/bad) in every language, autofix | ast-grep | Rust; the house's own rules are written here |
| Python lint, format, complexity | ruff | Rust |
| Python types | ty (1.0) | Rust; needs the repository's dependencies |
| Python module boundaries, cycles | tach | Rust |
| JS/TS lint | oxlint | Rust |
| JS/TS/CSS/JSON format | Biome | Rust; format only, lint is oxlint |
| JS/TS dead code, cycles, layer rules, hotspots | fallow | Rust |
| TypeScript types | tsc | reference type checker |
| Rust | clippy, rustfmt | |
| C | clang-tidy, clang-format | no Rust replacement |
| Shell | ShellCheck; shuck on trial | |
| Dockerfile | hadolint; droast on trial | |
| YAML | yamllint; ryl on trial | |
| Markdown | rumdl | Rust |
| TOML | taplo | Rust |
| GitHub Actions | zizmor (security), actionlint (correctness) | |
| Spelling in code and docs | typos | Rust |
| Duplicates, all languages | jscpd 5 (Rust port, `cpd`) | |
| Secrets | Kingfisher | Rust; live validation off (no network) |
| SQL, when present | sqruff | Rust |
| HTML | html-validate (standards and a11y presets); Biome HTML on trial | Biome's HTML support is still marked experimental |
| Jinja templates | djLint (lint and format); djangofmt on trial | djangofmt is Rust, format-focused |
| Python unused functions and classes | vulture (min confidence 60, the level of unused functions); ghostbuster or unref on trial | Rust candidates are young |
| Commit messages and PR titles | own check in the core | conventional commits |
| Tests | the repository's own tests, in the sandbox | as in repo-guard |

**Trial tools.** A young Rust tool (shuck, droast, ryl, Biome HTML, djangofmt, ghostbuster/unref) runs next to the
established one and only reports into a comparison log. It replaces the
established tool when the house standard says so, after both agree on the
owner's repositories.

**Licences in the tool images.** Some tools are GPL (for example ShellCheck,
djLint). They run as separate programs; the images' SBOM lists every licence.

## 7. Rules

### 7.1 Layers

The house standard lives in its own Git repository (`grethel-labs/house-rules`),
versioned by tags. The controller is set to a tag; changing the tag is an
explicit admin action, recorded in the event log.

```
house-rules/
  house.yaml                 # applies to every repository
  kinds/<kind>.yaml          # service, web-app, library, cli, infra, docs, ...
  languages/<language>.yaml  # python, typescript, rust, c, shell, ...
  patterns/<language>/*.yml  # ast-grep rule files
```

A layer file holds **native tool settings, namespaced by tool**, plus
references to rule files. There is no invented cross-tool rule language.

```yaml
# languages/python.yaml
ruff:
  select: [E, F, B, C90, I, N, UP, SIM, PL]
  mccabe: {max-complexity: 10}
ty: {rules: {possibly-unbound: error}}
tach: {exact: true}
patterns: [python/no-bare-except.yml, python/no-print-in-library.yml]
```

### 7.2 The repository file

Each repository may carry one file, `.quality-guard.yaml`:

```yaml
parts:                       # code kind per path; detection suggests one if missing
  - path: src/
    kind: service
  - path: web/
    kind: web-app
override:                    # any rule may be overridden
  - path: ruff.mccabe.max-complexity
    value: 15
    reason: "parser state machine, split tracked in #42"
  - path: patterns
    remove: [python/no-print-in-library.yml]
    reason: "CLI tool, print is its output"
```

- Every rule can be overridden (owner's decision).
- Each override must carry a `reason`. The report lists every override, so a
  reader sees where a repository differs from the house.
- `exclude` leaves paths out of the scan (test data, vendored code). Each entry
  carries a `reason` and is listed in the report.
- Without the file, quality-guard detects languages and suggests code kinds;
  the suggestion appears in the report.

### 7.3 Merge and render

1. Merge in order house → kind → language → repository. Scalars replace;
   maps merge; lists replace unless the override says `add` or `remove`.
2. A file belongs to the part with the longest matching path; its language
   comes from its extension and shebang.
3. Render the merged result into each tool's native config in a scratch
   directory outside the checkout.
4. Call each tool with its rendered config and in isolated mode, so files in
   the repository (`ruff.toml`, `.oxlintrc.json`, `biome.json`, ...) have no
   effect. The adapter test proves this for each tool.

### 7.4 Suppressions

Inline suppressions (`# noqa`, `// oxlint-disable`, `#[allow]`, ...) are
findings of their own (`house/suppression`), unless the merged rules allow
that suppression. The agent may never add one.

## 8. Pipelines

### 8.1 Check (the gate)

Triggered by a pull request or push webhook, by the API, or by the CLI.

- Scope: changed files. Graph tools (tach, fallow, jscpd, alint) run on the
  whole repository but report only findings that touch changed files.
- Tools run in parallel. Results are cached by tool version, rendered rule
  hash and file content hash.
- Gate setting per repository:
  - `new-findings` (default): fail on findings not present in the target
    branch's last full scan (matched by fingerprint).
  - `touched-files-clean`: every changed file must be fully clean.
  - `all-clean`: the whole repository must be clean.
- Goal to measure against: check under 60 seconds on a warm runner for a
  repository the size of opstend. Measured in CI; not promised before.

### 8.2 Full

After each merge on a watched branch (one or more branches per repository).
Scans everything, stores the findings as the new baseline for that branch.

- If a check needs a baseline that does not exist yet, the controller runs a
  full scan of the target branch first.
- When the controller moves to a new rules tag, it queues a full scan of
  every watched branch, because the old baselines no longer match.

### 8.3 Repair

Starts after a full scan when repair is enabled for the repository.

- **Without AI:** apply only tool autofixes (ruff, Biome, rustfmt,
  clang-format, ast-grep fixes, rumdl, taplo). Open one pull request.
- **With AI:** group findings into small batches (by rule and area; batch
  size limited). Per batch: coder agent fixes → the tools run again and must
  show the batch clean with no new findings → the repository's tests run in
  the sandbox → reviewer agents judge the diff → merge by policy. Several
  rounds as in repo-guard, with a call budget per job.
- **Hard checks on every agent patch, done by the controller without AI.**
  A violating patch is rejected, not merged. The patch may not:
  - touch `.quality-guard.yaml` or any tool config file;
  - add a suppression;
  - delete a test file;
  - touch a file under `.github/workflows/` (or the GitLab/Forgejo
    equivalent) unless the batch's findings are in that file.
  A patch that edits a CI workflow or removes a test function is never
  auto-merged; it stays a pull request for a person.
- **Merge policy per repository:** off, pull request only, or auto-merge when
  the batch is clean, no new findings, tests green, the required reviewers
  approve and the platform's CI is green. The merge names the reviewed SHA.

### 8.4 AI switch

AI can be turned off globally, per repository and per run (`"ai": false` in
the API, `--no-ai` in the CLI). With AI off, check and full run unchanged and
repair falls back to autofixes only.

## 9. Architecture

Same split as repo-guard:

- **Controller** (FastAPI, SQLite): repositories, rules tag, settings, runs,
  findings, baselines, model calls, merge decisions, web app, API.
  The decision step is a pure function over a snapshot, as `decide()` in
  repo-guard.
- **Runners**: any number, registered in the controller with a token. A runner
  clones, prepares and runs tools in the Podman sandbox and sends results back.
- **Tool images**: pinned by digest in `tools.lock`, grouped by language
  (core, python, web, rust, c). Runners pull them ahead of time.
- **Prepare step**: type checkers and clippy need the repository's
  dependencies. Dependencies are installed in the sandbox through the
  allowlist proxy (package registries only); analysis then runs with no
  network.
- **Results** are normalised to SARIF 2.1.0 and stored per commit SHA with a
  stable fingerprint per finding.

### 9.1 Adapter interface

Each tool has one adapter with four parts:

1. `applies(repo) -> bool`: is the tool needed for this repository?
2. `render(rules) -> files`: write the native config.
3. `run(scope) -> raw output`: the command, its image, isolated mode.
4. `parse(raw) -> SARIF results`: rule id, location, message, autofix.

Adding a language means adding adapters and house rule files, nothing else.

### 9.2 Shared code with repo-guard

The platform clients, model clients, sandbox, agent loop and merge decision
already exist in repo-guard. For 0.1 they are copied into quality-guard with a
note naming the origin commit. Extracting a shared library is a roadmap item
once both are stable.

## 10. Interfaces for pipelines

- **Webhooks** from GitHub, GitLab and Forgejo: pull request → check;
  push to a watched branch → full (then repair).
- **REST API** `/api/v1`, described by OpenAPI in `docs/openapi.json`:
  - `POST /api/v1/runs` with `repo`, `sha` or `ref`, `mode` (`check|full`),
    `ai` (bool) → run id.
  - `GET /api/v1/runs/{id}` → state and summary.
  - `GET /api/v1/runs/{id}/sarif` → SARIF 2.1.0.
- **Commit status / check run** on the platform, linking to the run.
- **CLI**: `quality-guard check --server URL --repo R --sha S --wait`;
  exit 0 = pass, 1 = findings fail the gate, 2 = error.
- **Auth**: pipeline tokens scoped to repositories and to `check` or `full`.
- The same API shape is planned for repo-guard in a separate design.

## 11. Web app

Repositories with their parts, rules tag, overrides and gate setting;
runs and findings by rule and file; repair pull requests and their state;
runners; models; trial tool comparison. English and German, light and dark,
same look as repo-guard.

## 12. How it is proven

- Unit tests for merging, rendering, fingerprints, gate decisions and the
  hard patch checks.
- One fixture repository per adapter with known violations: the adapter must
  find them, produce valid SARIF, and ignore a conflicting repository config.
- End-to-end against local Forgejo as in repo-guard: check gate on a pull
  request, full scan after merge, repair pull request, merge by policy.
  Once with AI (stand-in model), once with AI off.
- Read-only dry run against the owner's repositories (report only, no pull
  requests) before any repair is enabled there.
- README states what was tried live and what was not.

## 13. Approaches considered

- **A. Own lean core with one adapter per tool** — chosen by the owner.
  Fast, strict, full control over rendering.
- **B. MegaLinter as base plus own layer.** Rejected: large image, slower,
  rendering into two configuration layers, AGPL.
- **C. SonarQube Community as centre.** Rejected: no branch or pull request
  analysis in the free edition, heavy server, own rules are hard to write,
  does not fit rendering from one rule set.

## 14. Calls made without the owner (may be changed)

- Working name quality-guard; house rules in `grethel-labs/house-rules`,
  public like the other repositories.
- First house standard derived from the layout and conventions of opstend
  and repo-guard; strict where those repositories already comply.
- Each override needs a `reason`.
- Default gate `new-findings`; old findings shrink through repair.
- New repositories start with repair off and a read-only dry run; AI is on
  wherever a model is configured, and can be switched off at every level.
- Shared code copied from repo-guard for 0.1, library later.

## 15. Left to the builder

- Grouping of tool images and the image build.
- Store schema, batch size and call budget defaults.
- Fingerprint algorithm, as long as it survives line shifts.
- Exact CLI flags beyond those named here.
