"""The runner beside the controller learns its authority over the network.

The answer is fetched without checking the certificate; the proof under the runner's
token is what makes it trustworthy (see `server.local_runner`).
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from quality_guard import cli
from quality_guard.runner.client import ServerError, fetch_authority
from quality_guard.wire import authority_proof

TOKEN = "t" * 48


def _serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *more: str) -> Any:
    started: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(app=app))
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", TOKEN)
    arguments = ["server", "--data", str(tmp_path / "data"), "--public-url", "https://qg.lab"]
    assert cli.main([*arguments, *more]) == 0
    return started["app"]


async def _get(app: Any, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://server") as client:
        return await client.get(path)


def _answering(body: Any, status: int = 200, seen: list[httpx.Request] | None = None) -> Any:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return httpx.Response(status, content=content)

    return httpx.MockTransport(handle)


async def test_the_controller_hands_its_authority_with_a_proof_to_the_runner_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _serve(tmp_path, monkeypatch, "--local-runner")
    answer = await _get(app, "/runner/v1/authority")
    app.state.controller.close()
    assert answer.status_code == 200
    ca_pem = (tmp_path / "data" / "tls" / "ca.pem").read_text()
    assert answer.json() == {"ca_pem": ca_pem, "proof": authority_proof(TOKEN, ca_pem)}
    assert TOKEN not in answer.text


async def test_without_a_local_runner_it_hands_out_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _serve(tmp_path, monkeypatch)
    assert (await _get(app, "/runner/v1/authority")).status_code == 404
    app.state.controller.close()


@pytest.fixture
def authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    app = _serve(tmp_path, monkeypatch, "--local-runner")
    app.state.controller.close()
    found: dict[str, str] = app.state.authority.model_dump()
    return found


def test_the_runner_takes_it_when_the_proof_holds_and_never_sends_its_token(
    authority: dict[str, str],
) -> None:
    seen: list[httpx.Request] = []
    got = fetch_authority("https://server:8445", TOKEN, transport=_answering(authority, seen=seen))
    assert got == authority["ca_pem"]
    [request] = seen
    assert request.url.path == "/runner/v1/authority"
    assert request.method == "GET"
    assert "authorization" not in request.headers
    assert TOKEN not in str(request.url)


def test_the_runner_refuses_an_authority_another_token_vouches_for(
    authority: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Somebody in between with an authority of their own, but not the token.
    with pytest.raises(ServerError, match="proof"):
        fetch_authority("https://s", "u" * 48, transport=_answering(authority))
    forged = {"ca_pem": authority["ca_pem"].replace("A", "B", 1), "proof": authority["proof"]}
    with pytest.raises(ServerError, match="proof"):
        fetch_authority("https://s", TOKEN, transport=_answering(forged))


def test_the_runner_refuses_what_is_no_authority(authority: dict[str, str], tmp_path: Path) -> None:
    leaf = (tmp_path / "data" / "tls" / "server.pem").read_text()
    leaf = leaf[: leaf.index("-----END CERTIFICATE-----") + len("-----END CERTIFICATE-----\n")]
    with pytest.raises(ServerError, match="no authority"):
        fetch_authority(
            "https://s",
            TOKEN,
            transport=_answering({"ca_pem": leaf, "proof": authority_proof(TOKEN, leaf)}),
        )
    junk = "not a certificate"
    with pytest.raises(ServerError, match="not a certificate"):
        fetch_authority(
            "https://s",
            TOKEN,
            transport=_answering({"ca_pem": junk, "proof": authority_proof(TOKEN, junk)}),
        )


@pytest.mark.parametrize(
    ("body", "status", "said"),
    [
        (b"{}", 404, "no authority"),
        (b"<html>", 200, "unreadable"),
        (b'{"ca_pem": "x"}', 200, "unreadable"),
        (b'{"ca_pem": "\\u00e4", "proof": "00"}', 200, "proof"),
    ],
)
def test_the_runner_refuses_answers_it_cannot_read(body: bytes, status: int, said: str) -> None:
    with pytest.raises(ServerError, match=said):
        fetch_authority("https://s", TOKEN, transport=_answering(body, status))


def test_the_runner_command_trusts_the_fetched_authority(
    authority: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    class FakeRunner:
        def __init__(self, client: Any, work: Path, execute: Any) -> None:
            pass

        async def run_forever(self) -> None:
            return None

    def client(base_url: str, token: str, *, ca_pem: str = "") -> Any:
        seen["ca_pem"] = ca_pem
        return object()

    monkeypatch.setattr("quality_guard.cli.Runner", FakeRunner)
    monkeypatch.setattr("quality_guard.cli.ServerClient", client)
    monkeypatch.setattr("quality_guard.cli.fetch_authority", lambda server, token: (
        authority["ca_pem"] if (server, token) == ("https://server:8445", TOKEN) else ""
    ))  # fmt: skip
    arguments = ["runner", "--server", "https://server:8445", "--work", str(tmp_path / "w")]
    assert cli.main([*arguments, "--ca-from-server"]) == 0
    assert seen["ca_pem"] == authority["ca_pem"]
    with pytest.raises(SystemExit) as stopped:
        cli.main([*arguments, "--ca-from-server", "--ca", "x.pem"])
    assert stopped.value.code == 2


def test_the_runner_waits_for_the_controller_but_not_for_a_wrong_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", TOKEN)
    monkeypatch.setattr("quality_guard.cli.time.sleep", lambda _s: None)
    calls: list[str] = []

    def fails(server: str, token: str) -> str:
        calls.append(server)
        raise ServerError("the authority's proof does not match this runner's token")

    monkeypatch.setattr("quality_guard.cli.fetch_authority", fails)
    arguments = ["runner", "--server", "https://s", "--work", str(tmp_path / "w")]
    assert cli.main([*arguments, "--ca-from-server"]) == 2
    assert len(calls) == 1, "a wrong proof is no reason to wait"

    said: list[ServerError | str] = [ServerError("the controller did not answer: refused"), "PEM"]
    answers = iter(said)

    def starting(server: str, token: str) -> str:
        answer = next(answers)
        if isinstance(answer, ServerError):
            raise answer
        return answer

    monkeypatch.setattr("quality_guard.cli.fetch_authority", starting)
    monkeypatch.setattr("quality_guard.cli.Runner", lambda *a: type("R", (), {
        "run_forever": staticmethod(lambda: __import__("asyncio").sleep(0))
    })())  # fmt: skip
    monkeypatch.setattr("quality_guard.cli.ServerClient", lambda *a, **k: object())
    assert cli.main([*arguments, "--ca-from-server"]) == 0
