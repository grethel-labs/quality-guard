"""One whole cycle against a real Forgejo: webhooks, runner, sandbox, statuses, CLI.

It starts Forgejo in Podman, a controller and one runner from this checkout, sets them
up through the admin API and then checks, in order:

1. the first push to main gets a full run, which stores the baseline;
2. a pull request with a new violation gets quality-guard/check = failure;
3. a commit that fixes it gets success;
4. a pull request title that breaks the title rules gets failure;
5. merging starts a full run on main;
6. ``quality-guard check --wait`` on main exits 0.

With ``--timing-repo PATH`` it then pushes that repository and times its full run
(cold caches) and two checks of small changes (warm caches).

usage: uv run python scripts/e2e.py [--keep] [--timing-repo PATH]
It needs Podman, the tools image (scripts/tools_image.sh build) and network access
for the Forgejo image. Exit 0 only when every step passed.
"""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("e2e")
# The command of this checkout's environment, by its full path.
COMMAND = str(Path(sys.executable).with_name("quality-guard"))
FORGEJO = (
    "codeberg.org/forgejo/forgejo:17.0.2-rootless"
    "@sha256:020d7e5ed6228f147c9681a9c4a3bff485a07c59108e4731a2e94672f0f2202a"
)
CONTAINER = "qg-e2e-forgejo"
USER = "e2e"
APP_FILES = {
    "README.md": "# app\n\nA small library for the end-to-end run.\n",
    "LICENSE": "Apache License 2.0\n",
    # So that a configuration check runs inside the sandbox too.
    "Containerfile": (
        "FROM docker.io/library/debian:13.1-slim\nHEALTHCHECK CMD true\nUSER 10001\n"
    ),
    "SECURITY.md": "# Security\n\nReport problems to the maintainers.\n",
    "AGENTS.md": "# Agents\n\nKeep the house rules.\n",
    "CHANGELOG.md": "# Changelog\n\n## 0.1.0\n\n- First version.\n",
    ".quality-guard.yaml": "parts:\n  - path: .\n    kind: library\n",
    "app.py": (
        '"""A small module for the end-to-end run."""\n\n\n'
        "def double(value: int) -> int:\n"
        '    """Twice the value."""\n'
        "    return value * 2\n"
    ),
}
HELPER = (
    '"""Helpers."""\n\n\n'
    "def triple(value: int) -> int:\n"
    '    """Three times the value."""\n'
    "    return value * 3\n"
)


# How OpsTend starts an application's containers (opstend: workloads/plan.py), and what
# the adapter in integration/opstend adds for the runner.
OPSTEND_FLOOR = (
    "--cap-drop=ALL",
    "--cap-add=CHOWN,SETUID,SETGID,FOWNER,DAC_OVERRIDE",
    "--security-opt=no-new-privileges",
    "--userns=auto",
    "--pids-limit=1024",
)
SERVER_PORT = 8445
SUBNET = "10.89.77"
ADDRESSES = {"forgejo": f"{SUBNET}.10", "server": f"{SUBNET}.11", "runner": f"{SUBNET}.12"}
HOSTS = [f"--add-host={name}:{address}" for name, address in ADDRESSES.items()]
SERVER_COMMAND = [
    *("server", "--data", "/data", "--name", "server"),
    "--local-runner",
]
RUNNER_COMMAND = [
    *("--ca-from-server", "--work", "/work", "--nested"),
    *("--tools-rootfs", "/opt/quality-guard/tools-root"),
]


class Step:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.failed += not ok
        log.info("%s: %s%s", "passed" if ok else "FAILED", name, f" ({detail})" if detail else "")


def run(*argv: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(f"{argv[0]} {argv[1]} failed: {done.stderr.strip()[-2000:]}")
    return done.stdout.strip()


def wait_for(what: str, probe: Callable[[], Any], seconds: float = 900) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = probe()
        if found:
            return found
        time.sleep(1)
    raise SystemExit(f"timed out waiting for {what}")


class Forgejo:
    def __init__(self, port: int, keep: bool, network: str = "") -> None:
        self.url = f"http://127.0.0.1:{port}"  # for this script
        # For the controller and the runner: in containers they reach it by its name.
        self.inner_url = "http://forgejo:3000" if network else self.url
        self.keep = keep
        run("podman", "rm", "--force", CONTAINER)
        joined = [f"--network={network}:ip={ADDRESSES['forgejo']}", *HOSTS] if network else []
        run(
            "podman",
            "run",
            "--detach",
            f"--name={CONTAINER}",
            *joined,
            f"--publish=127.0.0.1:{port}:3000",
            "--env=FORGEJO__security__INSTALL_LOCK=true",
            f"--env=FORGEJO__server__ROOT_URL={self.inner_url}/",
            "--env=FORGEJO__database__DB_TYPE=sqlite3",
            "--env=FORGEJO__webhook__ALLOWED_HOST_LIST=*",
            # The controller's certificate is made by the controller for this run.
            "--env=FORGEJO__webhook__SKIP_TLS_VERIFY=true",
            FORGEJO,
        )
        wait_for("Forgejo", self._healthy, 180)
        password = secrets.token_urlsafe(18)
        run(
            "podman",
            "exec",
            CONTAINER,
            "forgejo",
            "admin",
            "user",
            "create",
            "--admin",
            f"--username={USER}",
            f"--password={password}",
            "--email=e2e@example.invalid",
            "--must-change-password=false",
        )
        self.token = run(
            "podman",
            "exec",
            CONTAINER,
            "forgejo",
            "admin",
            "user",
            "generate-access-token",
            f"--username={USER}",
            "--token-name=e2e",
            "--scopes=all",
            "--raw",
        )
        self.api = httpx.Client(
            base_url=f"{self.url}/api/v1/",
            headers={"Authorization": f"token {self.token}"},
            timeout=60,
        )

    def _healthy(self) -> bool:
        try:
            return httpx.get(f"{self.url}/api/healthz", timeout=5).status_code == 200
        except httpx.HTTPError:
            return False

    def call(self, method: str, path: str, body: Any = None) -> Any:
        response = self.api.request(method, path, json=body)
        if response.status_code >= 400:
            raise SystemExit(f"Forgejo {method} {path}: {response.status_code} {response.text}")
        return response.json() if response.content else None

    def git(self, folder: Path, *argv: str) -> str:
        header = f"http.extraHeader=Authorization: token {self.token}"
        env = os.environ | {"GIT_AUTHOR_NAME": USER, "GIT_COMMITTER_NAME": USER}
        env |= {
            "GIT_AUTHOR_EMAIL": "e2e@example.invalid",
            "GIT_COMMITTER_EMAIL": "e2e@example.invalid",
        }
        return run("git", "-c", header, *argv, cwd=folder, env=env)

    def has_branch(self, repository: str, branch: str) -> bool:
        found = self.api.get(f"repos/{USER}/{repository}/branches/{branch}")
        return found.status_code == 200

    def status(self, sha: str, context: str, repository: str = "app") -> str:
        """The final state of a commit status, or "" while it is missing or pending."""
        found = self.api.get(f"repos/{USER}/{repository}/commits/{sha}/statuses")
        if found.status_code != 200:
            return ""  # Forgejo has not indexed the push yet
        states = [s["status"] for s in found.json() if s["context"] == context]
        return states[0] if states and states[0] != "pending" else ""

    def close(self) -> None:
        if not self.keep:
            run("podman", "rm", "--force", CONTAINER)


class Controller:
    def __init__(self, work: Path, port: int) -> None:
        self.data = work / "controller"
        self.public = f"https://host.containers.internal:{port}"
        self.local = f"https://127.0.0.1:{port}"
        self.server = subprocess.Popen(
            [
                COMMAND,
                "server",
                "--data",
                str(self.data),
                "--public-url",
                self.public,
                "--listen",
                f"0.0.0.0:{port}",
            ],
            stdout=(work / "server.log").open("w"),
            stderr=subprocess.STDOUT,
        )
        self.ca = self.data / "tls" / "ca.pem"
        wait_for("the controller", self._healthy, 60)
        self.admin = (self.data / "admin-token").read_text().strip()
        self.api = httpx.Client(
            base_url=f"{self.local}/api/v1/admin/",
            headers={"Authorization": f"Bearer {self.admin}"},
            verify=str(self.ca),
            timeout=60,
        )
        self.runner: subprocess.Popen[bytes] | None = None

    def _healthy(self) -> bool:
        try:
            return httpx.get(f"{self.local}/healthz", verify=str(self.ca), timeout=5).is_success
        except (httpx.HTTPError, OSError):
            return False

    def call(self, method: str, path: str, body: Any = None) -> Any:
        response = self.api.request(method, path, json=body)
        if response.status_code >= 400:
            raise SystemExit(f"controller {method} {path}: {response.status_code} {response.text}")
        return response.json() if response.content else None

    def start_runner(self, work: Path, *extra: str) -> None:
        token_file = work / "runner-token"
        token_file.write_text(self.call("POST", "runners", {"name": "e2e"})["token"])
        token_file.chmod(0o600)
        self.runner = subprocess.Popen(
            [
                COMMAND,
                "runner",
                "--server",
                self.local,
                "--token-file",
                str(token_file),
                "--work",
                str(work / "runner"),
                "--ca",
                str(self.ca),
                *extra,
            ],
            stdout=(work / "runner.log").open("w"),
            stderr=subprocess.STDOUT,
        )

    def close(self) -> None:
        self.api.close()
        for name, process in (("the runner", self.runner), ("the controller", self.server)):
            if process is not None:
                process.terminate()
                try:
                    process.wait(30)
                except subprocess.TimeoutExpired:
                    log.warning("%s did not stop within 30 s; killed it", name)
                    process.kill()
                    process.wait()


class ContainerController(Controller):
    """The controller and the runner as containers of the service image, as in OpsTend."""

    def __init__(self, work: Path, port: int, image: str, network: str) -> None:
        self.work, self.image, self.network = work, image, network
        self.public = f"https://server:{SERVER_PORT}"
        self.local = f"https://127.0.0.1:{port}"
        self.runner_token = secrets.token_hex(24)
        for volume in ("data", "work"):
            run("podman", "volume", "rm", "--force", f"qg-e2e-{volume}")
        self._start(
            "server",
            [f"--publish=127.0.0.1:{port}:{SERVER_PORT}", "--read-only", "--tmpfs=/tmp"],
            ["--volume=qg-e2e-data:/data:Z"],
            [*SERVER_COMMAND, "--listen", f"0.0.0.0:{SERVER_PORT}"],
        )
        wait_for("the controller's authority", self._copied_authority, 60)
        self.ca = work / "ca.pem"
        wait_for("the controller", self._healthy, 60)
        self.admin = run("podman", "exec", "qg-e2e-server", "cat", "/data/admin-token")
        self.api = httpx.Client(
            base_url=f"{self.local}/api/v1/admin/",
            headers={"Authorization": f"Bearer {self.admin}"},
            verify=str(self.ca),
            timeout=60,
        )

    def _start(self, name: str, own: list[str], volumes: list[str], command: list[str]) -> None:
        run("podman", "rm", "--force", f"qg-e2e-{name}")
        env = [
            f"--env=QUALITY_GUARD_PUBLIC_URL={self.public}",
            f"--env=QUALITY_GUARD_RUNNER_TOKEN={self.runner_token}",
        ]
        run(
            "podman",
            "run",
            "--detach",
            f"--name=qg-e2e-{name}",
            f"--network={self.network}:ip={ADDRESSES[name]}",
            *HOSTS,
            *OPSTEND_FLOOR,
            *own,
            *volumes,
            *env,
            self.image,
            *command,
        )

    def _copied_authority(self) -> bool:
        done = subprocess.run(
            ["podman", "exec", "qg-e2e-server", "cat", "/data/tls/ca.pem"],
            capture_output=True,
            check=False,
        )
        if done.returncode == 0 and done.stdout:
            (self.work / "ca.pem").write_bytes(done.stdout)
            return True
        return False

    def start_runner(self, work: Path, *extra: str) -> None:
        self._start(
            "runner",
            ["--security-opt=unmask=/proc/*", "--memory=4g", "--cpus=4"],
            ["--volume=qg-e2e-work:/work:Z"],
            ["runner", "--server", self.public, *RUNNER_COMMAND],
        )

    def close(self) -> None:
        self.api.close()
        for name in ("runner", "server"):
            logs = subprocess.run(
                ["podman", "logs", f"qg-e2e-{name}"], capture_output=True, text=True, check=False
            )
            (self.work / f"{name}.log").write_text(logs.stdout + logs.stderr)
            run("podman", "rm", "--force", "--time=10", f"qg-e2e-{name}")


def push_files(forgejo: Forgejo, folder: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    forgejo.git(folder, "add", "--all")
    forgejo.git(folder, "commit", "--quiet", "--message", message)
    return forgejo.git(folder, "rev-parse", "HEAD")


def new_repository(forgejo: Forgejo, controller: Controller, name: str) -> dict[str, Any]:
    forgejo.call("POST", "user/repos", {"name": name, "default_branch": "main"})
    made: dict[str, Any] = controller.call(
        "POST", "repositories", {"connection": "forge", "full_name": f"{USER}/{name}"}
    )
    hook = {
        "type": "forgejo",
        "active": True,
        "events": ["push", "pull_request", "pull_request_sync"],
        "config": {
            "url": f"{controller.public}/api/v1/webhooks/{made['id']}",
            "content_type": "json",
            "secret": made["webhook_secret"],
        },
    }
    forgejo.call("POST", f"repos/{USER}/{name}/hooks", hook)
    return made


def timed(what: str, forgejo: Forgejo, sha: str, context: str) -> tuple[str, float]:
    started = time.monotonic()
    state = wait_for(what, lambda: forgejo.status(sha, context), 3600)
    return state, time.monotonic() - started


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--keep", action="store_true", help="leave Forgejo running")
    parser.add_argument("--timing-repo", help="a Git checkout to time a full run and checks on")
    parser.add_argument("--no-cgroups", action="store_true", help="pass --no-cgroups to the runner")
    parser.add_argument(
        "--work", help="an empty folder for logs and caches (default: a new temporary one)"
    )
    parser.add_argument(
        "--image", help="run the controller and the runner as containers of this service image"
    )
    parser.add_argument("--forgejo-port", type=int, default=13000)
    parser.add_argument("--controller-port", type=int, default=18443)
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    work = Path(options.work) if options.work else Path(tempfile.mkdtemp(prefix="qg-e2e-"))
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise SystemExit(f"{work} is not empty")
    log.info("logs in %s", work)
    network = ""
    if options.image:
        network = "qg-e2e"
        run("podman", "network", "rm", "--force", network)
        # Without DNS: rootless Podman needs a systemd user session for it. Names come
        # from fixed addresses instead.
        run("podman", "network", "create", "--disable-dns", f"--subnet={SUBNET}.0/24", network)
    forgejo = Forgejo(options.forgejo_port, options.keep, network)
    controller = (
        ContainerController(work, options.controller_port, options.image, network)
        if options.image
        else Controller(work, options.controller_port)
    )
    step = Step()
    try:
        cycle(forgejo, controller, work, step, options.no_cgroups)
        if options.timing_repo:
            timing(forgejo, controller, work, Path(options.timing_repo))
    finally:
        controller.close()
        forgejo.close()
        if network and not options.keep:
            run("podman", "network", "rm", "--force", network)
    log.info("every step passed" if not step.failed else f"{step.failed} steps failed")
    return 1 if step.failed else 0


def cycle(
    forgejo: Forgejo, controller: Controller, work: Path, step: Step, no_cgroups: bool
) -> None:
    controller.call(
        "POST",
        "connections",
        {
            "name": "forge",
            "kind": "forgejo",
            "base_url": forgejo.inner_url,
            "token": forgejo.token,
        },
    )
    forgejo.call("POST", "user/repos", {"name": "house-rules", "default_branch": "main"})
    rules = work / "house-rules"
    shutil.copytree(ROOT / "examples" / "house-rules", rules)
    forgejo.git(rules, "init", "--quiet", "--initial-branch=main")
    push_files(forgejo, rules, {}, "feat: the house rules")
    forgejo.git(rules, "push", "--quiet", f"{forgejo.url}/{USER}/house-rules.git", "main")
    # Forgejo indexes a pushed branch in the background.
    wait_for("the rules branch", lambda: forgejo.has_branch("house-rules", "main"), 60)
    controller.call(
        "PUT", "rules", {"connection": "forge", "repository": f"{USER}/house-rules", "ref": "main"}
    )
    new_repository(forgejo, controller, "app")
    controller.start_runner(work, *(["--no-cgroups"] if no_cgroups else []))
    secret = controller.call(
        "POST", "tokens", {"name": "ci", "repositories": [f"{USER}/app"], "modes": ["check"]}
    )["token"]

    app = work / "app"
    app.mkdir()
    remote = f"{forgejo.url}/{USER}/app.git"
    forgejo.git(app, "init", "--quiet", "--initial-branch=main")
    first = push_files(forgejo, app, APP_FILES, "feat: first version")
    forgejo.git(app, "push", "--quiet", remote, "main")
    state, seconds = timed("the first full run", forgejo, first, "quality-guard/full")
    step.check(
        "the first push to main gets a full run that passes",
        state == "success",
        f"{state}, {seconds:.0f} s",
    )

    forgejo.git(app, "checkout", "--quiet", "-b", "topic")
    bad = push_files(forgejo, app, {"helper.py": "import os\n\n" + HELPER}, "feat: add a helper")
    forgejo.git(app, "push", "--quiet", remote, "topic")
    pull = forgejo.call(
        "POST",
        f"repos/{USER}/app/pulls",
        {"head": "topic", "base": "main", "title": "feat: add a helper"},
    )
    state, seconds = timed("the check of the violation", forgejo, bad, "quality-guard/check")
    step.check("a new violation fails the check", state == "failure", f"{state}, {seconds:.0f} s")

    fixed = push_files(forgejo, app, {"helper.py": HELPER}, "fix: drop the unused import")
    forgejo.git(app, "push", "--quiet", remote, "topic")
    state, seconds = timed("the check of the fix", forgejo, fixed, "quality-guard/check")
    step.check("the fix passes the check", state == "success", f"{state}, {seconds:.0f} s")

    number = pull["number"]
    forgejo.call("PATCH", f"repos/{USER}/app/pulls/{number}", {"title": "add a helper"})
    state = wait_for(
        "the title check",
        lambda: forgejo.status(fixed, "quality-guard/check") == "failure" and "failure",
        600,
    )
    step.check("a title against the rules fails the check", state == "failure")
    forgejo.call("PATCH", f"repos/{USER}/app/pulls/{number}", {"title": "feat: add a helper"})
    state = wait_for(
        "the title check",
        lambda: forgejo.status(fixed, "quality-guard/check") == "success" and "success",
        600,
    )
    step.check("a good title passes again", state == "success")

    forgejo.call("POST", f"repos/{USER}/app/pulls/{number}/merge", {"Do": "merge"})
    merged = forgejo.call("GET", f"repos/{USER}/app/branches/main")["commit"]["id"]
    state, seconds = timed("the full run after the merge", forgejo, merged, "quality-guard/full")
    step.check("merging starts a full run", state == "success", f"{state}, {seconds:.0f} s")

    env = os.environ | {"QUALITY_GUARD_TOKEN": secret}
    done = subprocess.run(
        [
            COMMAND,
            "check",
            "--server",
            controller.local,
            "--repo",
            f"{USER}/app",
            "--sha",
            merged,
            "--ca",
            str(controller.ca),
            "--wait",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    step.check(
        "quality-guard check --wait exits 0",
        done.returncode == 0,
        done.stdout.strip() or done.stderr.strip(),
    )


def timing(forgejo: Forgejo, controller: Controller, work: Path, source: Path) -> None:
    name = "timing"
    new_repository(forgejo, controller, name)
    remote = f"{forgejo.url}/{USER}/{name}.git"
    copy = work / name
    run("git", "clone", "--quiet", "--no-hardlinks", str(source), str(copy))
    forgejo.git(copy, "push", "--quiet", remote, "HEAD:refs/heads/main")
    head = forgejo.git(copy, "rev-parse", "HEAD")

    def measure(what: str, sha: str, context: str) -> None:
        started = time.monotonic()
        state = wait_for(what, lambda: forgejo.status(sha, context, name), 3600)
        log.info("timing: %s: %s in %.0f s", what, state, time.monotonic() - started)

    measure("full run, cold caches", head, "quality-guard/full")
    forgejo.git(copy, "checkout", "--quiet", "-b", "timing")
    readme = copy / "README.md"
    for number in (1, 2):
        readme.write_text(readme.read_text() + f"\nTiming line {number}.\n")
        forgejo.git(copy, "commit", "--quiet", "--all", "--message", f"docs: timing line {number}")
        sha = forgejo.git(copy, "rev-parse", "HEAD")
        forgejo.git(copy, "push", "--quiet", "--force", remote, "timing")
        if number == 1:
            forgejo.call(
                "POST",
                f"repos/{USER}/{name}/pulls",
                {"head": "timing", "base": "main", "title": "docs: timing"},
            )
        measure(f"check {number}, warm caches", sha, "quality-guard/check")


if __name__ == "__main__":
    sys.exit(main())
