"""One run on a runner: Git, rules and scan put together, with stand-in tools."""

import contextlib
from collections.abc import AsyncGenerator, Iterator, Mapping, Sequence
from pathlib import Path

import pytest

from fakes import FakeAdapter, FakeExecutor
from git_server import TOKEN, USERNAME, GitServer
from quality_guard.execute import Executor, ProcessResult
from quality_guard.runner.job import ToolsConfig, execute
from quality_guard.runner.sandbox import Limits, Mount
from quality_guard.scan import ScanError
from quality_guard.wire import GitCredential, Order, RepositoryRef, RulesRef, RunResult

HOUSE = Path(__file__).parent / "fixtures" / "house"
CREDENTIAL = GitCredential(username=USERNAME, token=TOKEN)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[GitServer]:
    made = GitServer(tmp_path / "server")
    rules = {str(p.relative_to(HOUSE)): p.read_text() for p in HOUSE.rglob("*") if p.is_file()}
    rules["house.yaml"] = rules["house.yaml"].replace(
        "gate: new-findings", "gate: all-clean\n  commit-titles:\n    types: [feat, fix]"
    )
    made.create("rules", rules)
    made.create("app", {"a.py": "x\n", "b.py": "y\n"})
    yield made
    made.stop()


class Boxes:
    """Stands in for Podman: records what each sandbox would mount."""

    def __init__(self, executor: Executor) -> None:
        self.executor = executor
        self.mounts: list[tuple[Mount, ...]] = []
        self.envs: list[dict[str, str]] = []
        self.relays: list[Path | None] = []

    @contextlib.asynccontextmanager
    async def __call__(
        self, mounts: Sequence[Mount], env: Mapping[str, str], relay: Path | None
    ) -> AsyncGenerator[Executor]:
        self.mounts.append(tuple(mounts))
        self.envs.append(dict(env))
        self.relays.append(relay)
        yield self.executor


def order(server: GitServer, sha: str, **more: object) -> Order:
    fields: dict[str, object] = {
        "run_id": 1,
        "repository": RepositoryRef(
            kind="forgejo",
            base_url="http://x",
            full_name="acme/app",
            clone_url=server.url("app"),
            default_branch="main",
        ),
        "credential": CREDENTIAL,
        "rules": RulesRef(
            clone_url=server.url("rules"), sha=server.head("rules", "main"), credential=CREDENTIAL
        ),
        "mode": "check",
        "sha": sha,
        "base": "main",
        "fetch_ref": "refs/heads/topic",
    } | more
    return Order.model_validate(fields)


def tools(tmp_path: Path, boxes: Boxes) -> ToolsConfig:
    return ToolsConfig(
        image="unused",
        limits=Limits(),
        cache=tmp_path / "cache",
        parallel=2,
        adapters=(FakeAdapter(),),
        sandbox=boxes,
    )


async def run(tmp_path: Path, made: Order, boxes: Boxes | None = None) -> RunResult:
    lines: list[str] = []
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    result = await execute(
        made, work, lines.append, tools(tmp_path, boxes or Boxes(FakeExecutor()))
    )
    assert lines
    return result


async def test_a_check_reports_only_the_changed_files_and_the_titles(
    server: GitServer, tmp_path: Path
) -> None:
    sha = server.commit("app", "topic", {"b.py": "changed\n"}, "wip")
    boxes = Boxes(FakeExecutor())
    result = await run(tmp_path, order(server, sha, titles=["feat: the title"]), boxes)
    assert result.sha == sha
    assert result.base_sha == server.head("app", "main")
    assert result.changed == ["b.py"]
    assert {f.path for f in result.findings if f.tool == "a"} == {"b.py"}
    titles = [f for f in result.findings if f.rule == "house/commit-title"]
    assert [f.message.split(" is not")[0] for f in titles] == ["'wip'"]
    assert result.gate == "all-clean"
    assert "a" in result.tools
    checkout = tmp_path / "work" / "checkout"
    rules = tmp_path / "work" / "rules"
    shared = boxes.mounts[0]
    assert Mount(checkout) in shared
    assert Mount(rules) in shared
    scratch = tmp_path / "work" / "scratch"
    assert Mount(scratch / "config") in shared
    assert [m.source for m in shared if m.writable] == [scratch / "output"]


async def test_a_full_run_has_no_changed_files(server: GitServer, tmp_path: Path) -> None:
    sha = server.head("app", "main")
    result = await run(
        tmp_path, order(server, sha, mode="full", base="", fetch_ref="refs/heads/main")
    )
    assert result.changed is None
    assert {f.path for f in result.findings if f.tool == "a"} == {"a.py", "b.py"}


OVERRIDE = """\
override:
  - path: house.gate
    value: touched-files-clean
    reason: the team works through old findings first
"""


@pytest.mark.parametrize(
    ("source", "gate"), [("head", "touched-files-clean"), ("base", "all-clean")]
)
async def test_overrides_can_be_taken_from_the_base(
    server: GitServer, tmp_path: Path, source: str, gate: str
) -> None:
    sha = server.commit("app", "topic", {".quality-guard.yaml": OVERRIDE}, "feat: own gate")
    result = await run(tmp_path, order(server, sha, overrides_from=source))
    assert result.gate == gate


async def test_the_rules_come_from_the_rules_repository(server: GitServer, tmp_path: Path) -> None:
    own = (
        (HOUSE / "house.yaml")
        .read_text()
        .replace("gate: new-findings", "gate: touched-files-clean")
    )
    sha = server.commit("app", "topic", {"house.yaml": own}, "feat: my own house")
    result = await run(tmp_path, order(server, sha))
    assert result.gate == "all-clean"


async def test_a_tool_that_fails_is_no_result(server: GitServer, tmp_path: Path) -> None:
    sha = server.commit("app", "topic", {"b.py": "changed\n"}, "feat: x")
    broken = Boxes(FakeExecutor(outputs={"a": ProcessResult(2, "garbage", "crash")}))
    with pytest.raises(ScanError):
        await run(tmp_path, order(server, sha), broken)


async def test_the_cache_is_kept_per_repository(server: GitServer, tmp_path: Path) -> None:
    sha = server.commit("app", "topic", {"b.py": "changed\n"}, "feat: x")
    await run(tmp_path, order(server, sha))
    folders = list((tmp_path / "cache").iterdir())
    assert len(folders) == 1
    assert folders[0].name.startswith("acme_app-")


class Installer(FakeExecutor):
    """Answers npm ci as if it had installed something."""

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        if argv[:2] == ["npm", "ci"]:
            (cwd / "node_modules").mkdir()
            return ProcessResult(0, "", "")
        return await super().run(argv, cwd, timeout)


async def test_dependencies_are_installed_through_the_proxy_and_mounted_read_only(
    server: GitServer, tmp_path: Path
) -> None:
    sha = server.commit(
        "app", "topic", {"web/package.json": "{}", "web/package-lock.json": "{}"}, "feat: web"
    )
    boxes = Boxes(Installer())
    result = await run(tmp_path, order(server, sha), boxes)
    install, shared = boxes.mounts[0], boxes.mounts[1]
    assert boxes.relays[0] is not None
    assert boxes.relays[1] is None
    checkout = tmp_path / "work" / "checkout"
    modules = next(m for m in shared if m.target == checkout / "web" / "node_modules")
    assert not modules.writable
    assert any(m.writable for m in install)
    assert "prepare: npm in web" in result.notes


async def test_without_prepare_nothing_is_installed(server: GitServer, tmp_path: Path) -> None:
    sha = server.commit(
        "app", "topic", {"web/package.json": "{}", "web/package-lock.json": "{}"}, "feat: web"
    )
    boxes = Boxes(Installer())
    await run(tmp_path, order(server, sha, prepare=False), boxes)
    assert boxes.relays == [None]
