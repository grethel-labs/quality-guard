"""The ``quality-guard`` command. Exit 0: passed, 1: findings fail the gate, 2: error."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn

from quality_guard import __version__
from quality_guard.adapters.registry import ADAPTERS, TRIALS
from quality_guard.cache import ResultCache
from quality_guard.detect import git_command
from quality_guard.execute import LocalExecutor
from quality_guard.findings import Finding
from quality_guard.gate import BaselineError, GateResult, GateSetting, decide_gate, load_baseline
from quality_guard.remote import CREDENTIAL_VARIABLE, RemoteOptions, run_remote
from quality_guard.rules.effective import effective_rules
from quality_guard.rules.house import ConfigError, HouseRules, load_house
from quality_guard.rules.merge import RuleError
from quality_guard.rules.repofile import load_repo_file
from quality_guard.runner.client import ServerClient
from quality_guard.runner.job import ToolsConfig, execute
from quality_guard.runner.main import Runner
from quality_guard.runner.sandbox import Limits
from quality_guard.sarif import to_sarif
from quality_guard.scan import Mode, ScanError, ScanResult, scan
from quality_guard.server.app import create_app
from quality_guard.server.state import ADMIN_FILE
from quality_guard.server.tls import ensure_certificate
from quality_guard.terminal import printable
from quality_guard.trials import compare_trials

_SHOWN = 100


class _UsageError(Exception):
    """The command cannot do what was asked."""


def _git(checkout: Path, *arguments: str) -> list[str]:
    done = subprocess.run(
        [git_command(), "-c", "core.fsmonitor=false", *arguments],
        cwd=checkout,
        capture_output=True,
        check=False,
    )
    if done.returncode:
        raise _UsageError(f"git: {done.stderr.decode(errors='replace').strip()}")
    return [n.decode("utf-8", "surrogateescape") for n in done.stdout.split(b"\0") if n]


def _changed(checkout: Path, reference: str) -> set[str]:
    """Files that differ from where ``reference`` and HEAD parted, committed or not."""
    # Without rename detection a moved file is listed under its old and its new name.
    options = ("diff", "--name-only", "--no-renames", "-z", "--end-of-options")
    return set(_git(checkout, *options, f"{reference}...HEAD", "--")) | set(
        _git(checkout, *options, "HEAD", "--")
    )


def _titles(checkout: Path, reference: str) -> list[str]:
    """The subjects of the commits on HEAD since it parted from ``reference``."""
    return _git(
        checkout, "log", "-z", "--format=%s", "--end-of-options", f"{reference}..HEAD", "--"
    )


def _gate_setting(checkout: Path, house: HouseRules, chosen: str | None) -> GateSetting:
    if chosen:
        return GateSetting(chosen)
    repo = load_repo_file(checkout, house)
    kind = next((p.kind for p in repo.parts if p.path == ""), "") if repo else ""
    value = effective_rules(house, repo, kind).get("house", {}).get("gate")
    try:
        return GateSetting(value or GateSetting.NEW_FINDINGS)
    except ValueError as error:
        raise _UsageError(f"rules: house.gate: unknown setting {value!r}") from error


def _report(result: ScanResult, gate: GateResult, setting: GateSetting) -> dict[str, Any]:
    return {
        "passed": gate.passed,
        "gate": setting.value,
        "failing": [asdict(f) for f in gate.failing],
        "findings": dict(sorted(Counter(f.tool for f in result.findings).items())),
        "tools": dict(result.tools),
        "overrides": [{"path": o.path, "reason": o.reason} for o in result.overrides],
        "excluded": [{"path": e.path, "reason": e.reason} for e in result.excluded],
        "suggested_parts": [
            {"path": p.part.path, "kind": p.part.kind} for p in result.suggested_parts
        ],
        "notes": list(result.notes),
        "trials": [asdict(row) for row in compare_trials(result, TRIALS)],
        "seconds": round(result.seconds, 2),
    }


def _line(finding: Finding) -> str:
    place = f"{finding.path or '(repository)'}:{finding.line}"
    return printable(f"{place}: {finding.tool} {finding.rule}: {finding.message}")


def _summary(report: dict[str, Any], failing: Sequence[Finding]) -> str:
    lines = [_line(finding) for finding in failing[:_SHOWN]]
    if len(failing) > _SHOWN:
        lines.append(f"... and {len(failing) - _SHOWN} more")
    counts = ", ".join(f"{tool} {count}" for tool, count in report["findings"].items())
    lines.append(f"findings: {counts or 'none'}")
    lines += [f"override {o['path']}: {o['reason']}" for o in report["overrides"]]
    lines += [f"excluded {e['path']}: {e['reason']}" for e in report["excluded"]]
    lines += [
        f"suggested part: {p['path'] or '.'} looks like {p['kind'] or 'an unknown kind'}"
        for p in report["suggested_parts"]
    ]
    lines += [f"note: {note}" for note in report["notes"]]
    lines += [
        f"trial {t['trial']} vs {t['established']}: both {t['both']}, "
        f"only trial {t['only_trial']}, only established {t['only_established']}"
        for t in report["trials"]
    ]
    verdict = "passed" if report["passed"] else f"failed: {len(failing)} findings"
    lines.append(
        f"{verdict} (gate {report['gate']}, {len(report['tools'])} tools, {report['seconds']} s)"
    )
    return "\n".join(printable(line) for line in lines)


def _scan(arguments: argparse.Namespace) -> int:
    checkout = Path(arguments.path)
    mode = Mode(arguments.mode)
    if mode is Mode.CHECK and not arguments.changed_from:
        raise _UsageError("--mode check needs --changed-from")
    house = load_house(Path(arguments.house))
    # Settled before the tools run: a missing baseline should not cost a whole scan.
    setting = _gate_setting(checkout, house, arguments.gate)
    baseline = load_baseline(Path(arguments.baseline)) if arguments.baseline else None
    if setting is GateSetting.NEW_FINDINGS and baseline is None:
        raise _UsageError("baseline required for the gate 'new-findings' (--baseline FILE)")
    changed = _changed(checkout, arguments.changed_from) if mode is Mode.CHECK else None
    result = asyncio.run(
        scan(
            checkout,
            house,
            mode,
            LocalExecutor(),
            changed=changed,
            cache=ResultCache(Path(arguments.cache)) if arguments.cache else None,
            adapters=ADAPTERS,
            trials=TRIALS,
            titles=_titles(checkout, arguments.changed_from) if mode is Mode.CHECK else (),
        )
    )
    gate = decide_gate(result.findings, setting, changed, baseline)
    if arguments.sarif:
        document = to_sarif(result.findings, result.tools)
        Path(arguments.sarif).write_text(json.dumps(document, indent=1), encoding="utf-8")
    report = _report(result, gate, setting)
    print(json.dumps(report) if arguments.json else _summary(report, gate.failing))
    return 0 if gate.passed else 1


def _listen(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise _UsageError(f"--listen needs HOST:PORT, not {text!r}")
    return host.strip("[]"), int(port)


def _server(arguments: argparse.Namespace) -> int:
    data = Path(arguments.data)
    host, port = _listen(arguments.listen)
    if bool(arguments.cert) != bool(arguments.key):
        raise _UsageError("--cert and --key go together")
    app = create_app(data, public_url=arguments.public_url)
    if arguments.cert:
        certificate, key = Path(arguments.cert), Path(arguments.key)
    else:
        names = tuple(n for n in [urlsplit(arguments.public_url).hostname] if n)
        certificate, key, authority = ensure_certificate(data / "tls", names)
        logging.info("runners and pipelines trust this certificate: %s", authority)
    logging.info("the administrator's token is in %s", data / ADMIN_FILE)
    try:
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level="warning",
            ssl_certfile=str(certificate),
            ssl_keyfile=str(key),
        )
    finally:
        app.state.controller.close()
    return 0


def _runner(arguments: argparse.Namespace) -> int:
    token_file = Path(arguments.token_file)
    if not token_file.is_file():
        raise _UsageError(f"the runner's token file is missing: {token_file}")
    work = Path(arguments.work)
    ca_pem = Path(arguments.ca).read_text(encoding="ascii") if arguments.ca else ""
    tools = ToolsConfig(
        image=arguments.tools_image,
        limits=Limits(cgroups=not arguments.no_cgroups),
        cache=work / "cache",
    )
    client = ServerClient(arguments.server, token_file.read_text().strip(), ca_pem=ca_pem)
    runner = Runner(client, work / "runs", lambda o, folder, log: execute(o, folder, log, tools))
    with contextlib.suppress(KeyboardInterrupt):  # the operator stopped it
        asyncio.run(runner.run_forever())
    return 0


def _remote(arguments: argparse.Namespace) -> int:
    options = RemoteOptions(
        server=arguments.server,
        repo=arguments.repo,
        sha=arguments.sha,
        mode=arguments.command,
        token=os.environ.get(CREDENTIAL_VARIABLE, "").strip(),
        base=arguments.base or "",
        wait=arguments.wait,
        ai=not arguments.no_ai,
        sarif=Path(arguments.sarif) if arguments.sarif else None,
        ca=Path(arguments.ca) if arguments.ca else None,
    )
    return asyncio.run(run_remote(options, out=sys.stdout, err=sys.stderr))


def _service_commands(commands: Any) -> None:
    server = commands.add_parser("server", help="run the controller")
    server.add_argument("--data", required=True, help="folder for the database and keys")
    server.add_argument("--public-url", required=True, help="where people and runners reach it")
    server.add_argument("--listen", default="0.0.0.0:8443", help="HOST:PORT")
    server.add_argument("--cert", help="certificate file; without it one is made")
    server.add_argument("--key", help="key file of --cert")
    runner = commands.add_parser("runner", help="run scans for a controller")
    runner.add_argument("--server", required=True, help="the controller's URL")
    runner.add_argument("--token-file", required=True, help="file with the runner's token")
    runner.add_argument("--work", required=True, help="folder for checkouts and caches")
    runner.add_argument(
        "--tools-image",
        default=os.environ.get("QUALITY_GUARD_TOOLS_IMAGE", "localhost/quality-guard-tools:dev"),
    )
    runner.add_argument("--ca", help="certificate of the controller's authority")
    runner.add_argument(
        "--no-cgroups", action="store_true", help="for hosts without cgroup delegation"
    )
    for mode in ("check", "full"):
        remote = commands.add_parser(mode, help=f"start a {mode} run on a controller")
        remote.add_argument("--server", required=True, help="the controller's URL")
        remote.add_argument("--repo", required=True, help="full name, such as acme/app")
        remote.add_argument("--sha", required=True, help="the commit")
        remote.add_argument("--base", help="check: compare with; full: the branch it scans")
        remote.add_argument("--wait", action="store_true", help="wait and exit with the result")
        remote.add_argument("--no-ai", action="store_true", help="no AI for this run")
        remote.add_argument("--sarif", help="write the findings to this file (with --wait)")
        remote.add_argument("--ca", help="certificate of the controller's authority")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quality-guard",
        description="Check repositories against one house standard.",
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    commands = parser.add_subparsers(dest="command")
    command = commands.add_parser("scan", help="scan a Git checkout")
    command.add_argument("path", help="the checkout")
    command.add_argument("--house", required=True, help="folder with the house rules")
    command.add_argument("--mode", choices=[m.value for m in Mode], default=Mode.FULL.value)
    command.add_argument("--changed-from", help="check mode: compare with this commit or branch")
    command.add_argument("--gate", choices=[s.value for s in GateSetting])
    command.add_argument("--baseline", help="SARIF file of an earlier full scan")
    command.add_argument("--sarif", help="write the findings to this file")
    command.add_argument("--cache", help="folder to keep per-file results in")
    command.add_argument("--json", action="store_true", help="print the summary as JSON")
    _service_commands(commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.version:
        print(f"quality-guard {__version__}")
        return 0
    handlers = {"scan": _scan, "server": _server, "runner": _runner}
    handlers |= {"check": _remote, "full": _remote}
    if arguments.command not in handlers:
        parser.print_help()
        return 2
    if arguments.command in ("server", "runner"):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per poll otherwise
    try:
        return handlers[arguments.command](arguments)
    except ScanError as error:
        problems = "\n".join(f"error: {printable(p)}" for p in error.problems)
        print(problems, file=sys.stderr)
    except (_UsageError, ConfigError, RuleError, BaselineError, OSError) as error:
        print(f"error: {printable(str(error))}", file=sys.stderr)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b"").decode(errors="replace").strip()
        print(f"error: {printable(detail or str(error))}", file=sys.stderr)
    except Exception as error:
        # A crash must never look like "findings fail the gate".
        print(f"error: {type(error).__name__}: {printable(str(error))}", file=sys.stderr)
    return 2
