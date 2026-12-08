# Contributing

## Set-up

Python 3.13 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run ruff check --no-cache . && uv run ruff format --check . && uv run mypy && uv run pytest
scripts/tools_image.sh build && scripts/tools_image.sh test    # needs Podman
```

CI runs these, and CodeQL (`security-extended`) looks at Python and the workflows. All of
it has to pass, and code scanning has to show no open alert; an alert is fixed in the
code, not dismissed.

## Rules

- Tests need no network.
- Commits and pull request titles follow
  [Conventional Commits](https://www.conventionalcommits.org/).
- Keys, data directories and databases are never committed.
