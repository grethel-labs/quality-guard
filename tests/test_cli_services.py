"""The server, runner, check and full commands, without starting anything for real."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from quality_guard import cli
from quality_guard.server.app import create_app
from quality_guard.server.runs import Runs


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
