"""Plan 1's adapter fixtures and one whole run, with every tool in the Podman sandbox."""

import contextlib
import os
from collections.abc import AsyncGenerator, Iterator, Sequence
from pathlib import Path

import pytest

from adapter_harness import FIXTURES, copy_fixture, expectation, run_adapter_fixture
from git_server import TOKEN, USERNAME, GitServer
from quality_guard.adapters.registry import ADAPTERS
from quality_guard.execute import Executor
from quality_guard.runner.job import ToolsConfig, execute
from quality_guard.runner.sandbox import Limits, Mount, Sandbox
from quality_guard.wire import GitCredential, Order, RepositoryRef, RulesRef

pytestmark = pytest.mark.podman

IMAGE = os.environ.get("TOOLS_IMAGE", "localhost/quality-guard-tools:dev")
LIMITS = Limits(cgroups=os.environ.get("QG_CGROUPS", "1") != "0")
CREDENTIAL = GitCredential(username=USERNAME, token=TOKEN)


@contextlib.asynccontextmanager
async def sandboxed(mounts: Sequence[Mount]) -> AsyncGenerator[Executor]:
    async with Sandbox(IMAGE, mounts, {}, LIMITS) as box:
        yield box


@pytest.mark.parametrize("name", sorted(adapter.name for adapter in ADAPTERS))
async def test_each_adapter_finds_its_fixture_in_the_sandbox(name: str, tmp_path: Path) -> None:
    fixture = FIXTURES / name
    adapter = next(a for a in ADAPTERS if a.name == name)
    result = await run_adapter_fixture(adapter, fixture, tmp_path, sandboxed)
    found = {(f.rule, f.path, f.line, f.fixable) for f in result.findings if f.tool == name}
    for entry in expectation(fixture)["findings"]:
        wanted = (entry["rule"], entry["path"], entry["line"], entry.get("fixable", False))
        assert wanted in found, f"missing {wanted}; found {sorted(found)}"
    assert result.tools[name]


@pytest.fixture
def server(tmp_path: Path) -> Iterator[GitServer]:
    made = GitServer(tmp_path / "server")
    house = FIXTURES / "shellcheck" / "house"
    made.create(
        "rules", {str(p.relative_to(house)): p.read_text() for p in house.rglob("*") if p.is_file()}
    )
    made.create("app", {"README.md": "# app\n"})
    yield made
    made.stop()


async def test_a_whole_run_finds_the_shell_fixture_through_the_sandbox(
    server: GitServer, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    copy_fixture(FIXTURES / "shellcheck", source)
    files = {
        str(p.relative_to(source)): p.read_text()
        for p in source.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(source).parts
    }
    sha = server.commit("app", "topic", files, "feat: a script")
    order = Order(
        run_id=1,
        repository=RepositoryRef(
            kind="forgejo",
            base_url="http://x",
            full_name="acme/app",
            clone_url=server.url("app"),
            default_branch="main",
        ),
        credential=CREDENTIAL,
        rules=RulesRef(
            clone_url=server.url("rules"), sha=server.head("rules", "main"), credential=CREDENTIAL
        ),
        mode="check",
        sha=sha,
        base="main",
        fetch_ref="refs/heads/topic",
    )
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    tools = ToolsConfig(image=IMAGE, limits=LIMITS, cache=tmp_path / "cache", parallel=4)
    result = await execute(order, work, lambda _text: None, tools)
    found = {(f.rule, f.path, f.line) for f in result.findings if f.tool == "shellcheck"}
    for entry in expectation(FIXTURES / "shellcheck")["findings"]:
        assert (entry["rule"], entry["path"], entry["line"]) in found
