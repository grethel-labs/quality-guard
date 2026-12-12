# Operating the controller

quality-guard runs as one controller and one or more runners.

- The **controller** (`quality-guard server`) receives webhooks, keeps the runs, the
  baselines and the platform tokens in one SQLite file, and sets the commit statuses
  `quality-guard/check` and `quality-guard/full`. It runs no repository code.
- A **runner** (`quality-guard runner`) asks the controller for work, fetches the commit
  and the house rules, installs the dependencies if the repository allows it, runs the
  scan in Podman and hands back the result. It needs no open port.
- A **pipeline** (`quality-guard check` or `full`) starts a run through the API and may
  wait for its result. It needs neither Podman nor the tools.

The routes are in [api.md](api.md).

## What happens on a pull request

1. The platform sends a webhook. The controller checks its signature and queues a
   check of the head commit against the target branch, with the pull request's title.
2. The status `quality-guard/check` turns `pending`.
3. A runner claims the run, fetches both commits and the house rules at the chosen
   commit, and scans the changed files with the merged rules.
4. With the gate `new-findings` (the default), findings already in the baseline of the
   target branch do not fail the run. The baseline is the last full run of that branch;
   if there is none, the check waits for one, which the controller queues itself.
5. The status turns `success` or `failure`, with a summary such as "1 new finding
   (0 known)".

A push to a watched branch (default: the default branch) queues a full run, whose
findings become the new baseline. A new commit of the house rules queues a full run of
every watched branch.

## Set it up

Everything below was run in the end-to-end test (`scripts/e2e.py`) against Forgejo.

### Controller

```sh
quality-guard server --data /srv/quality-guard --public-url https://qg.example.org:8443
```

- At the first start it writes the administrator's token to `DATA/admin-token` and,
  without `--cert` and `--key`, makes its own certificate authority and a server
  certificate for the public URL's host name, `localhost`, `127.0.0.1` and `::1` in
  `DATA/tls`. Runners and pipelines trust `DATA/tls/ca.pem` with `--ca`.
- `--listen` defaults to `0.0.0.0:8443`.
- Platform tokens are stored encrypted with `DATA/secret.key`. Back up the whole folder.

### Rules, platform and repositories

With the administrator's token (`Authorization: Bearer qga_...`):

1. `POST /api/v1/admin/connections` with the platform account: `kind` is `github`,
   `gitlab`, `forgejo` or `gitea`; `base_url` the platform's address; `token` a token
   that may read the repositories and set commit statuses.

2. Push the house rules to a repository on that platform (start from
   [`examples/house-rules`](../examples/house-rules)) and choose them with
   `PUT /api/v1/admin/rules` (`connection`, `repository`, `ref`).

3. `POST /api/v1/admin/repositories` for each repository. The answer carries the
   webhook's address and secret.

4. On the platform, add the webhook with content type JSON and these events:

   | Platform | Events |
   | --- | --- |
   | GitHub | push, pull requests |
   | Forgejo, Gitea | push, pull request, pull request synchronized |
   | GitLab | push events, merge request events; the secret goes into "Secret token" |

### Runner

```sh
quality-guard runner --server https://qg.example.org:8443 --token-file runner-token \
    --work /var/lib/quality-guard-runner --ca ca.pem
```

- The token comes from `POST /api/v1/admin/runners`; keep it in a file only the runner's
  user can read.
- The host needs Podman (rootless works) and the tools image. `--tools-image` names it;
  the default is `$QUALITY_GUARD_TOOLS_IMAGE` or `localhost/quality-guard-tools:dev`,
  built with `scripts/tools_image.sh build`.
- `--no-cgroups` is for hosts whose user has no cgroup delegation; the sandbox then has
  no memory, CPU or process limits.
- Checkouts live in `WORK/runs` and are removed after each run; caches of results and
  installed dependencies live in `WORK/cache`.

### Controller and runner as containers

The image `ghcr.io/grethel-labs/quality-guard` (from 0.1.0, `container/service/Containerfile`)
holds both parts and the tools' files. That is how OpsTend runs them
([`integration/opstend`](../integration/opstend/README.md)), and how this runs by hand:

```sh
token=$(openssl rand -hex 24)
podman run -d --name qg-server --read-only --tmpfs /tmp -p 8445:8445 -v qg-data:/data \
    -e QUALITY_GUARD_PUBLIC_URL=https://qg.example.org:8445 -e QUALITY_GUARD_RUNNER_TOKEN=$token \
    ghcr.io/grethel-labs/quality-guard:0.1.0 \
    server --data /data --listen 0.0.0.0:8445 --name server --local-runner
podman run -d --name qg-runner --security-opt unmask=/proc/* \
    -v qg-work:/work -e QUALITY_GUARD_RUNNER_TOKEN=$token \
    ghcr.io/grethel-labs/quality-guard:0.1.0 \
    runner --server https://server:8445 --ca-from-server --work /work \
    --nested --tools-rootfs /opt/quality-guard/tools-root
```

(The runner must reach the server by the name `server`: a shared network with that alias.)

- `--local-runner` registers the runner `local` with the token in
  `QUALITY_GUARD_RUNNER_TOKEN` (at least 24 characters); a changed token replaces it.
  The controller then also hands its authority to that runner, with a proof under the
  token: `--ca-from-server` takes it only when the proof matches
  ([API](api.md#runners)). The two need no shared folder; with `--userns=auto` each
  container has user IDs of its own, and Podman gives a shared volume to the last
  one that mounted it.
- `--handover DIR` writes the authority's certificate (`ca.pem`) to a folder instead,
  for setups where the runner reads it from there (`--ca`).
- `--tools-rootfs DIR` runs each sandbox from a folder of files instead of an image:
  no image store, nothing copied per scan, the root mounted read-only.
- `--nested` is for a runner inside a container: its sandboxes map only the runner's
  own user (no subordinate IDs), share its UTS namespace and have no cgroup limits of
  their own; the container's limits apply. They keep their own mount, PID, IPC and
  network namespaces, with no network, no capabilities and a read-only root.
- The runner's container needs `unmask=/proc/*`, so that the sandboxes can mount their
  own `/proc`, and nothing else: no extra capability, no device, no host user namespace.
  Storage uses the `vfs` driver, which needs no `/dev/fuse`. On hosts with AppArmor
  its profile must allow user namespaces and the mounts of a container inside them;
  OpsTend brings such a profile (`opstend-nested`). Podman's default profile denies
  both.

### Pipeline

```sh
export QUALITY_GUARD_TOKEN=qgp_...
quality-guard check --server https://qg.example.org:8443 --ca ca.pem \
    --repo acme/app --sha "$COMMIT" --base main --wait
```

The token comes from `POST /api/v1/admin/tokens` and is limited to its repositories and
modes. Exit codes: 0 passed, 1 failed the gate, 2 error or the run did not finish.
`--sarif FILE` writes the findings for code scanning.

## The sandbox

Every scan runs in a container of the tools image with no network, no capabilities, a
read-only root, the user's own ID and limits on memory, CPU and processes. The checkout
and the house rules are mounted read-only; the rendered tool configuration lives in a
read-only folder outside the checkout and only an output folder is writable.

Installing dependencies (on by default, `prepare: false` switches it off per
repository) runs in a second container of the same kind whose only way out is a proxy
in the runner that lets through pypi.org, files.pythonhosted.org, registry.npmjs.org,
crates.io, index.crates.io and static.crates.io. It uses the lock files only
(`uv.lock`, `package-lock.json`, `Cargo.lock`) and runs no install scripts and no
builds. The result is cached per repository and mounted read-only into the scan, so
that type checkers see the imports.

## Tried and not tried

Tried on 2026-12-12 on one host with rootless Podman (no cgroup delegation, so
`--no-cgroups`):

- `scripts/e2e.py` against Forgejo 17.0.2 in Podman, the controller over TLS with its
  own authority, one runner: the first push to main got a full run and a baseline; a
  pull request with an unused import got `quality-guard/check` = failure (ruff F401);
  the fixing commit got success; renaming the pull request to a title against the rules
  got failure, renaming it back success; the merge got a full run; and
  `quality-guard check --wait` exited 0. A check of the small test repository took 9 s
  from push to status.
- The same run with a copy of opstend (Python and a TypeScript front end): the first
  full run, with cold caches, took 19 s from push to status. It installed the
  dependencies (`uv` for the project, `npm` for `web`, 348 MB through the proxy), ran
  25 tools in 9.4 s and recorded 11,390 findings as the baseline, most of them `typos`
  warnings on translated texts. With the dependencies in place `tsc` ran and `ty`
  reported 691 findings (899 on 2026-12-08 without dependencies, on an older commit,
  so the two numbers are not strictly comparable). Two checks of a one-line change
  to `README.md` then took 9 and 10 s from push to status (4.3 s of scanning; a runner
  asks for work every 5 s). The goal was under 60 s.

Not tried:

- GitHub and GitLab: the webhook parsing and the status calls are tested against
  recorded payloads only.
- A whole runner with cgroup limits on. The sandbox tests run with them in CI
  (`ubuntu-24.04`, rootless Podman); the runs above did not.
- More than one runner, a runner on another host.
- A controller behind a reverse proxy.
- The AI step: `--no-ai` and the `ai` flag are stored but nothing uses them yet.
- An installation through OpsTend itself, a scan on a host other than this one, and
  Ubuntu's restriction of user namespaces.

Tried on 2026-12-12 with the service image:

- Rootless Podman on one host, with OpsTend's container options (all capabilities
  dropped but five, no new privileges, `--userns=auto`, 1024 processes) and
  `unmask=/proc/*` for the runner: `scripts/e2e.py --image` passed all six steps, the
  runner taking the authority from the controller (`--ca-from-server`).
- Debian 13 with Podman 5.4.2 and AppArmor, rootful as OpsTend runs it: both parts
  started with exactly the commands OpsTend builds from the adapter, the runner under
  OpsTend's profile `opstend-nested`. It took the authority and asked for work. A
  sandbox started inside it saw 6 processes, only the loopback interface, a read-only
  root, one user ID and no capabilities; AppArmor denied nothing. Under the profile of
  every container AppArmor refused the sandbox (`userns_create`, then its mounts).
