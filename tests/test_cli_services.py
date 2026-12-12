"""The server, runner, check and full commands, without starting anything for real."""

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509

from quality_guard import cli
from quality_guard.clock import utc_now
from quality_guard.platforms.factory import build_platform
from quality_guard.runner.job import ToolsConfig
from quality_guard.secretbox import token_hash
from quality_guard.server.app import create_app
from quality_guard.server.runs import Runs
from quality_guard.server.state import open_controller


def test_the_server_makes_its_certificate_and_listens_where_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(options))
    data = tmp_path / "data"
    code = cli.main(
        [
            "server",
            "--data",
            str(data),
            "--public-url",
            "https://qg.lab:8443",
            "--listen",
            "127.0.0.1:9443",
        ]
    )
    assert code == 0
    assert (started["host"], started["port"]) == ("127.0.0.1", 9443)
    assert Path(started["ssl_certfile"]).is_file()
    assert Path(started["ssl_keyfile"]).is_file()
    assert (data / "tls" / "ca.pem").is_file()
    assert (data / "admin-token").is_file()


def test_the_server_takes_a_certificate_only_with_its_key(tmp_path: Path) -> None:
    cert = tmp_path / "c.pem"
    cert.write_text("x")
    arguments = [
        "server",
        "--data",
        str(tmp_path),
        "--public-url",
        "https://q",
        "--cert",
        str(cert),
    ]
    assert cli.main(arguments) == 2


def test_a_runner_without_its_token_file_does_not_start(tmp_path: Path) -> None:
    arguments = ["runner", "--server", "https://q", "--token-file", str(tmp_path / "none")]
    assert cli.main([*arguments, "--work", str(tmp_path / "work")]) == 2


def test_check_reads_the_token_from_the_environment_and_never_prints_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUALITY_GUARD_TOKEN", "qgp_very-secret")
    code = cli.main(
        ["check", "--server", "https://127.0.0.1:1", "--repo", "acme/app", "--sha", "a" * 40]
    )
    printed = capsys.readouterr()
    assert code == 2
    assert "did not answer" in printed.err
    assert "very-secret" not in printed.out + printed.err


def test_check_without_a_token_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("QUALITY_GUARD_TOKEN", raising=False)
    code = cli.main(["full", "--server", "https://q", "--repo", "a/b", "--sha", "a" * 40])
    assert code == 2
    assert "QUALITY_GUARD_TOKEN" in capsys.readouterr().err


async def test_the_controller_sweeps_while_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swept = asyncio.Event()

    async def sweep(_runs: Runs) -> None:
        swept.set()

    monkeypatch.setattr(Runs, "sweep", sweep)
    app = create_app(tmp_path / "data", public_url="https://q", sweep_every=0.01)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(swept.wait(), 5)
    app.state.controller.close()


RUNNER_TOKEN = "r" * 48


def _serve(monkeypatch: pytest.MonkeyPatch, data: Path, *more: str) -> dict[str, Any]:
    started: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(app=app, **options))
    assert cli.main(["server", "--data", str(data), *more]) == 0
    return started


def _local_runners(data: Path) -> list[tuple[int, str, bool]]:
    """Each runner: its ID, its name, and whether the current token is its token."""
    controller = open_controller(data, build_platform, utc_now, "https://q")
    current = token_hash(os.environ["QUALITY_GUARD_RUNNER_TOKEN"])
    try:
        mine = controller.store.runner_by_token(current)
        return [
            (r.id, r.name, mine is not None and mine.id == r.id) for r in controller.store.runners()
        ]
    finally:
        controller.close()


def test_the_server_registers_the_runner_beside_it_and_hands_over_its_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUALITY_GUARD_PUBLIC_URL", "https://qg.lab:8445")
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", RUNNER_TOKEN)
    data, handover = tmp_path / "data", tmp_path / "handover"
    flags = ["--name", "server", "--handover", str(handover), "--local-runner"]
    started = _serve(monkeypatch, data, *flags)
    certificate = x509.load_pem_x509_certificate(Path(started["ssl_certfile"]).read_bytes())
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {"qg.lab", "server"} <= set(names.get_values_for_type(x509.DNSName))
    assert (handover / "ca.pem").read_bytes() == (data / "tls" / "ca.pem").read_bytes()
    [first] = _local_runners(data)
    assert first[1:] == ("local", True)
    _serve(monkeypatch, data, *flags)
    assert _local_runners(data) == [first]
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", "s" * 48)
    _serve(monkeypatch, data, *flags)
    [second] = _local_runners(data)
    assert second[1:] == ("local", True)


@pytest.mark.parametrize("token", ["", "short"])
def test_a_local_runner_needs_a_long_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", token)
    arguments = ["server", "--data", str(tmp_path), "--public-url", "https://q", "--local-runner"]
    assert cli.main(arguments) == 2


def test_a_runner_in_a_container_takes_its_token_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", RUNNER_TOKEN)
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    seen: dict[str, Any] = {}

    class FakeRunner:
        def __init__(self, client: Any, work: Path, execute: Any) -> None:
            seen["token"] = client._client.headers["Authorization"]
            seen["execute"] = execute

        async def run_forever(self) -> None:
            await seen["execute"](None, Path("/w"), print)

    async def fake_execute(order: Any, folder: Path, log: Any, tools: ToolsConfig) -> None:
        seen["tools"] = tools

    monkeypatch.setattr("quality_guard.cli.Runner", FakeRunner)
    monkeypatch.setattr("quality_guard.cli.ServerClient", _plain_client)
    monkeypatch.setattr("quality_guard.cli.execute", fake_execute)
    root = tmp_path / "tools-root"
    arguments = ["runner", "--server", "https://server:8445", "--work", str(tmp_path / "w")]
    arguments += ["--ca", str(ca), "--tools-rootfs", str(root), "--nested"]
    assert cli.main(arguments) == 0
    assert seen["token"] == f"Bearer {RUNNER_TOKEN}"
    tools = seen["tools"]
    assert tools.image == root
    assert tools.limits.nested


def _plain_client(base_url: str, token: str, *, ca_pem: str = "") -> Any:
    from quality_guard.runner.client import ServerClient

    return ServerClient(base_url, token)


def test_a_runner_waits_for_the_authority_then_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUALITY_GUARD_RUNNER_TOKEN", RUNNER_TOKEN)
    monkeypatch.setattr("quality_guard.cli.WAIT_FOR_FILES", 0.0)
    arguments = ["runner", "--server", "https://q", "--work", str(tmp_path / "w")]
    assert cli.main([*arguments, "--ca", str(tmp_path / "later.pem")]) == 2
