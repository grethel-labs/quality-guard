# quality-guard

Enforces one house standard for repository structure, logic structure and code rules,
across every language in a repository.

**Status: early development, no release.** What exists:

- the analysis core: a command that scans a Git checkout with about thirty tools under
  one set of rules;
- a controller that takes webhooks from GitHub, GitLab and Forgejo or Gitea and sets
  commit statuses, runners that scan in a Podman sandbox, and an API with a command for
  pipelines; see [docs/operations.md](docs/operations.md).

The AI repair step and the web interface are designed but not built.

## What a scan does

1. Finds the languages of every file and the kind of code of every part.
2. Merges the rules: house, kind of code, language, then the repository's own overrides.
3. Writes each tool's configuration into a folder outside the checkout. Configuration
   files in the repository have no effect.
4. Runs the tools in parallel, plus its own checks of the repository layout and of
   comments that switch a tool off.
5. Decides: exit 0 passed, 1 findings fail the gate, 2 something did not work. A tool
   that crashes or prints something unexpected is never reported as a clean result.

No AI is involved in a scan.

## Run it

The tools image holds every tool at the version in [`tools.lock`](tools.lock). The scan
runs in it without network access.

```sh
scripts/tools_image.sh build
scripts/tools_image.sh scan /path/to/checkout examples/house-rules --gate all-clean
```

`CONTAINER_ENGINE=docker` uses Docker instead of Podman. `quality-guard scan --help`
lists the options: check mode for changed files only, a baseline for the gate
`new-findings`, SARIF 2.1.0 output, JSON summary and a result cache.

## Rules

[`examples/house-rules`](examples/house-rules) is a starting point. A repository may
carry one file, `.quality-guard.yaml`:

```yaml
parts:
  - path: web
    kind: web-app
override:
  - path: ruff.mccabe.max-complexity
    value: 20
    reason: "state machine of the parser"
exclude:
  - path: vendor
    reason: "third-party code, updated by script"
```

Declare a front end as its own part of kind `web-app`: the example rules add the Vite
types only there. Every rule can be overridden, except that a repository cannot make a
tool load code from a path (plugins and the like). Every override and exclusion needs a reason and appears in
the report. In the rules, `<tool>.enabled: false` switches a tool off, `<tool>.level`
sets the level of its findings and `<tool>.warn-rules` makes single rules warn only.

`trivy` checks the configuration of images, Terraform, Kubernetes and the like with
the checks built into the pinned release; its HIGH and CRITICAL findings are errors. It
looks for no secrets (that is `kingfisher`) and no vulnerable packages, and a file it
cannot read means the scan did not work, not that it passed. That includes a Helm chart
it skips and a Terraform module it would have to download. A broken Kubernetes file is
not recognised as one and is left to `yamllint`.

## Tried and not tried

Tried on 2026-12-08, full scan with the example rules in the tools image:

| Repository | Tools that ran | Time | Findings failing `all-clean` |
|---|---|---|---|
| quality-guard | 20 | 4.7 s | none |
| repo-guard | 26 | 4.9 s | 27 comments that switch a check off |
| opstend | 22 | 8.9 s | 777 such comments, 2 dummy passwords in test URLs, 1 file name |

A check of one changed file in opstend took 4 s (8 s including container start), against
a goal of under 60 s. Through the controller and a runner, with the dependencies
installed, see [docs/operations.md](docs/operations.md#tried-and-not-tried).

Read these numbers with care:

- No dependencies were installed in the scanned clones. `tsc` was therefore left out,
  and most of the `ty` warnings (89 in repo-guard, 899 in opstend) are likely imports it
  could not resolve; that was not examined.
- Translated texts make up much of the `typos` warnings.
- `clippy`, `rustfmt`, `sqruff` and `djlint` have only run on test files; none of the
  scanned repositories has Rust, SQL or Jinja templates.
- `clippy` needs a `Cargo.lock` and dependencies that are already downloaded. It builds
  the project, so it runs code from the repository.
- The secret scanner skips some files by their name, seen with `package-lock.json` and
  below `node_modules/`, and has no switch for it.
- Tools on trial (`shuck`, `droast`, `ryl`, Biome for HTML, `djangofmt`) are compared
  with the established tool and never fail a scan.

## OpsTend

[`integration/opstend/adapter.yaml`](integration/opstend/adapter.yaml) installs the
controller and one runner as an application of [OpsTend](https://github.com/grethel-labs/opstend),
from the signed image of a release.

## More

Running the controller and runners: [docs/operations.md](docs/operations.md); the API:
[docs/api.md](docs/api.md). The design is in
[`docs/superpowers/specs`](docs/superpowers/specs), the plans in
[`docs/superpowers/plans`](docs/superpowers/plans).

## Licence

Apache-2.0.
