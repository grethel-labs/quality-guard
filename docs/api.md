# API

The controller has a JSON API under `/api/v1`. Its description is
[`openapi.json`](openapi.json) (OpenAPI 3.1; a test checks that it is current). A running
controller serves it at `/api/openapi.json`, with a browsable page at `/api/docs`.

Every call carries a token: `Authorization: Bearer <token>`. There are three kinds.

| Prefix | Who has it | What it may do |
| --- | --- | --- |
| `qga_` | the administrator; written to `admin-token` in the data folder at the first start | `/api/v1/admin/...` |
| `qgp_` | a pipeline; made by the administrator | start and read runs of its repositories, in its modes |
| `qgr_` | a runner; made by the administrator | `/runner/v1/...` |

A token is shown once, in the answer that makes it. The controller keeps only a hash.

## Pipelines

### Start a run

```http
POST /api/v1/runs
{"repo": "acme/app", "mode": "check", "sha": "<40 hex>", "base": "main", "ai": true}
```

- Name the commit by `sha` or by `ref` (a branch, a tag or a commit), not both.
- `mode` is `check` (compare with `base`, default: the default branch) or `full`
  (scan everything and keep the result as the baseline of `branch`; default: the
  default branch). A full run of a `ref` other than the default branch names `branch`.
- `ai` is stored with the run. Nothing uses it yet.

The answer is `201` with the new run, or `200` with the open run that already checks
the same commit against the same branch with the same rules.

| Answer | Why |
| --- | --- |
| `403` | the token may not start runs of this mode |
| `404` | no such repository, or not one of the token's |
| `409` | the repository is switched off, or no house rules are chosen |
| `422` | the request names no commit or two, the platform does not know the ref, or a full run of another ref names no branch |

### Follow it

```http
GET /api/v1/runs/{id}
```

```json
{"id": 12, "repo": "acme/app", "mode": "check", "sha": "...", "base": "main",
 "branch": "", "state": "done", "conclusion": "fail", "summary": "1 new finding (3 known)",
 "error": "", "findings": {"total": 4, "failing": 1}, "notes": []}
```

`state` is `queued`, `waiting` (for a full run that makes the baseline), `running`,
`done`, `error` or `superseded` (a newer request took its place). `conclusion` is
`pass` or `fail` once the run is `done`.

### Fetch the findings

```http
GET /api/v1/runs/{id}/sarif
```

SARIF 2.1.0 with every finding of the run; `409` until the run is `done`.

## Administration

| Route | What it does |
| --- | --- |
| `POST /api/v1/admin/connections` | a platform account: `name`, `kind` (`github`, `gitlab`, `forgejo`, `gitea`), `base_url`, `token`, `ca_pem` |
| `POST /api/v1/admin/repositories` | a repository of a connection; the answer carries the webhook's URL and secret |
| `PATCH /api/v1/admin/repositories/{id}` | `watched` branches, `gate`, `overrides_from` (`head` or `base`), `prepare`, `enabled` |
| `POST /api/v1/admin/runners` | a runner; the answer carries its token |
| `POST /api/v1/admin/tokens` | a pipeline token for `repositories` and `modes` |
| `PUT /api/v1/admin/rules` | the house rules: `connection`, `repository`, `ref`. A new commit queues a full run of every watched branch |

Each has a `GET` that lists what exists, without secrets; runners and tokens can be
deleted.

## Webhooks

Each repository has its own address, `POST /api/v1/webhooks/{id}`, and secret; both are
in the answer that adds the repository. Set them up on the platform for push and pull
request events, with content type JSON.

| Platform | Signature |
| --- | --- |
| GitHub | `X-Hub-Signature-256` (HMAC-SHA256 of the body) |
| Forgejo, Gitea | `X-Forgejo-Signature` or `X-Gitea-Signature` (HMAC-SHA256, hex) |
| GitLab | `X-Gitlab-Token` (the secret itself) |

| Event | Run |
| --- | --- |
| pull request opened, reopened, new commits, title or target branch changed | check of the head against the target branch, with the title |
| push to a watched branch | full run of that branch |
| push to another branch | check against the default branch |
| anything else: tags, deleted branches, closed pull requests, other events | none (`204`) |

A wrong or missing signature is `401`; a delivery over 5 MB is `413`.

## Runners

A runner calls three routes with its `qgr_` token.

| Route | What it does |
| --- | --- |
| `POST /runner/v1/claim` | takes the oldest queued run: the order with the repository, the rules commit and one credential for each; `204` when there is none |
| `POST /runner/v1/runs/{id}/log` | sends log lines; each call also tells the controller the run is alive |
| `POST /runner/v1/runs/{id}/complete` | hands in the result or the error |

Only the runner that holds a run may log or complete it (else `409`). A run that is
silent for 10 minutes is queued again; after 3 attempts it ends as an error.

`GET /runner/v1/authority` needs no token. Only a controller started with
`--local-runner` and its own authority answers it (else `404`): with the authority's
certificate (`ca_pem`) and `proof`, the hex HMAC-SHA256 under the local runner's token
of `quality-guard authority v1\n` followed by `ca_pem`. A runner with
`--ca-from-server` fetches it without checking the certificate, takes it only when
the proof matches its token and the certificate is an authority, and from then on
trusts that authority alone. That is how the runner beside the controller in one
application learns it without a shared folder.
