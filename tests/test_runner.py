from pathlib import Path

import httpx

from quality_guard.runner.client import ServerClient
from quality_guard.runner.main import Execute, LogSink, Runner
from quality_guard.wire import (
    GitCredential,
    Order,
    RepositoryRef,
    RulesRef,
    RunResult,
)

TOKEN = "repo-token-1234"
RULES_TOKEN = "rules-token-5678"


def order() -> Order:
    return Order(
        run_id=4,
        repository=RepositoryRef(
            kind="forgejo", base_url="u", full_name="a/b", clone_url="u", default_branch="main"
        ),
        credential=GitCredential(username="x", token=TOKEN),
        rules=RulesRef(
            clone_url="r", sha="1" * 40, credential=GitCredential(username="x", token=RULES_TOKEN)
        ),
        mode="check",
        sha="a" * 40,
        base="main",
        fetch_ref="",
    )


class Server:
    def __init__(self, refuse_results: int = 0) -> None:
        self.bodies: list[str] = []
        self.handed = False
        self.refuse_results = refuse_results

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(request.content.decode())
        if request.url.path.endswith("/claim"):
            if self.handed:
                return httpx.Response(204)
            self.handed = True
            return httpx.Response(200, json=order().model_dump(mode="json"))
        if request.url.path.endswith("/complete") and self.refuse_results:
            self.refuse_results -= 1
            return httpx.Response(413, json={"detail": "the request is too large"})
        return httpx.Response(204)


async def run_once(tmp_path: Path, execute: Execute, server: Server | None = None) -> Server:
    server = server or Server()
    client = ServerClient("https://qg", "qgr_x", transport=httpx.MockTransport(server.handle))
    runner = Runner(client, tmp_path / "work", execute)
    assert await runner.run_once()
    assert not await runner.run_once()
    await client.aclose()
    return server


async def test_tokens_printed_or_raised_by_a_run_never_reach_the_controller(
    tmp_path: Path,
) -> None:
    seen: list[Path] = []

    async def leaky(order: Order, work: Path, log: LogSink) -> RunResult:
        seen.append(work)
        (work / "scratch").write_text("x")
        log(f"cloning with {TOKEN} and {RULES_TOKEN}\n")
        raise RuntimeError(f"fetch failed for https://x:{TOKEN}@host")

    server = await run_once(tmp_path, leaky)
    sent = "".join(server.bodies)
    assert TOKEN not in sent
    assert RULES_TOKEN not in sent
    assert "cloning with ***" in sent
    assert '"ok":false' in sent
    assert not seen[0].exists()


async def test_a_result_is_handed_in_and_the_work_folder_removed(tmp_path: Path) -> None:
    seen: list[Path] = []

    async def fine(order: Order, work: Path, log: LogSink) -> RunResult:
        seen.append(work)
        assert work.stat().st_mode & 0o077 == 0
        return RunResult(sha=order.sha)

    server = await run_once(tmp_path, fine)
    assert '"ok":true' in server.bodies[-2]
    assert f'"sha":"{"a" * 40}"' in server.bodies[-2]
    assert not seen[0].exists()


async def test_a_result_the_controller_refuses_is_handed_in_as_an_error(tmp_path: Path) -> None:
    async def fine(order: Order, work: Path, log: LogSink) -> RunResult:
        return RunResult(sha=order.sha)

    server = await run_once(tmp_path, fine, Server(refuse_results=1))
    results = [b for b in server.bodies if '"ok"' in b]
    assert len(results) == 2
    assert '"ok":false' in results[1]
    assert "413" in results[1]


async def test_a_leftover_work_folder_does_not_stop_the_runner(tmp_path: Path) -> None:
    leftover = tmp_path / "work" / "run-4"
    (leftover / "locked").mkdir(parents=True)
    (leftover / "locked" / "file").write_text("x")
    (leftover / "locked").chmod(0o500)
    seen: list[Path] = []

    async def fine(order: Order, work: Path, log: LogSink) -> RunResult:
        seen.append(work)
        assert not any(work.iterdir())
        return RunResult(sha=order.sha)

    try:
        server = await run_once(tmp_path, fine)
    finally:
        (leftover / "locked").chmod(0o700)
    assert '"ok":true' in server.bodies[-2]
    assert seen[0] != leftover
