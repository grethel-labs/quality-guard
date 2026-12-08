# Working on this repository

quality-guard renders a layered house standard into each tool's own configuration, runs
the tools and reports findings. Read `README.md` and the design in
`docs/superpowers/specs` first; `CONTRIBUTING.md` has the rules.

## Before every push

```sh
uv run ruff check --no-cache . && uv run ruff format --check . && uv run mypy && uv run pytest
scripts/tools_image.sh build && scripts/tools_image.sh test    # needs Podman
```

## Things that are easy to get wrong

- **Only rendered rules reach a tool.** A configuration file in the checked repository
  must have no effect. Every adapter has a test that proves it.
- **A failed tool is an error, never a clean result.**
- **One tool per job.** Trial tools only report into the comparison, never into the gate.
- **The checked repository is foreign data.** Do not follow its links out of the
  checkout and do not build shell command lines from its file names.
- **Do not suppress scanner alerts.** Fix them in the code.

## Writing

English, short, plain. State what is built and how it was tested. Say what was not tried.
