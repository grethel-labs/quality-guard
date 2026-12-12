"""Dependencies for the type checkers, installed before the analysis.

ty needs a Python environment, tsc a ``node_modules`` folder and clippy the crates of
``Cargo.lock``. They are installed in a sandbox whose only way out is the proxy, which
lets package registries pass and nothing else. No command runs repository or package
code: uv builds nothing, npm runs no scripts, cargo only downloads. Results are kept
per repository, keyed by the files that decide them, and mounted read-only into the
analysis.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from quality_guard.execute import Executor
from quality_guard.runner.proxy import AllowlistProxy
from quality_guard.runner.sandbox import Mount

Manager = Literal["uv", "pip", "npm", "cargo"]
# Opens a sandbox with these mounts and environment whose way out is the proxy socket.
PrepareBox = Callable[
    [Sequence[Mount], Mapping[str, str], Path], AbstractAsyncContextManager[Executor]
]

_LOCKS: dict[str, Manager] = {
    "uv.lock": "uv",
    "requirements.txt": "pip",
    "package-lock.json": "npm",
    "Cargo.lock": "cargo",
}
# The files whose content decides what a manager installs, next to its lock file.
_INPUTS: dict[Manager, tuple[str, ...]] = {
    "uv": ("pyproject.toml", "uv.lock", ".python-version"),
    "pip": ("requirements.txt",),
    "npm": ("package.json", "package-lock.json", ".npmrc"),
    "cargo": ("Cargo.toml", "Cargo.lock"),
}
_TIMEOUT = 1200
_DONE = ".done"


class PrepareError(Exception):
    """A dependency could not be installed; the run cannot prove anything without it."""


@dataclass(frozen=True)
class Step:
    manager: Manager
    folder: str  # relative to the checkout; "" is its root
    inputs: tuple[str, ...]  # tracked files of the folder that decide the result
    key: str


@dataclass(frozen=True)
class Prepared:
    env: Mapping[str, str] = field(default_factory=dict)
    mounts: tuple[Mount, ...] = ()
    notes: tuple[str, ...] = ()


def _inside(tree: Path, name: str) -> Path:
    """The regular file ``name`` of the checkout. The runner reads and copies these files
    outside the sandbox, so a link may only lead to another file of the checkout."""
    path = (tree / name).resolve()
    if not path.is_relative_to(tree.resolve()) or not path.is_file():
        raise PrepareError(f"{name} is not a file in the checkout")
    return path


def plan_steps(tree: Path, tracked: Sequence[str], *, salt: str) -> list[Step]:
    """One step per lock file of the checkout, ordered by folder.

    ``salt`` names the tools image: an environment made with another Python or Node
    is not reused.
    """
    names = set(tracked)
    found: dict[tuple[str, Manager], Step] = {}
    for name in sorted(names):
        path = PurePosixPath(name)
        manager = _LOCKS.get(path.name)
        if manager is None or "node_modules" in path.parts:
            continue
        folder = "" if str(path.parent) == "." else str(path.parent)
        prefix = f"{folder}/" if folder else ""
        if manager == "uv" and f"{prefix}pyproject.toml" not in names:
            continue
        if manager == "pip" and f"{prefix}uv.lock" in names:
            continue
        inputs = tuple(f"{prefix}{n}" for n in _INPUTS[manager] if f"{prefix}{n}" in names)
        digest = hashlib.sha256(f"{salt}\0{manager}\0{folder}".encode())
        for item in inputs:
            digest.update(b"\0" + item.encode() + b"\0" + _inside(tree, item).read_bytes())
        found[(folder, manager)] = Step(manager, folder, inputs, digest.hexdigest())
    return [found[k] for k in sorted(found)]


def _python_env(cache: Path) -> dict[str, str]:
    return {"UV_CACHE_DIR": str(cache), "UV_PYTHON_DOWNLOADS": "never", "UV_NO_PROGRESS": "1"}


def _cargo_home(cache: Path) -> Path:
    """One for all lock files of a repository: crates are stored by name and version."""
    return cache / "cargo-home"


def _commands(step: Step, tree: Path, dest: Path) -> tuple[Path, dict[str, str], list[list[str]]]:
    """Where the step runs, its environment, and its commands."""
    source = tree / step.folder
    scratch = dest / ".cache"
    if step.manager == "uv":
        env = _python_env(scratch) | {"UV_PROJECT_ENVIRONMENT": str(dest / "venv")}
        sync = ["uv", "sync", "--frozen", "--no-install-project", "--no-build", "--no-config"]
        return source, env, [sync]
    if step.manager == "pip":
        venv = dest / "venv"
        install = ["uv", "pip", "install", "--no-config", "--python", str(venv / "bin" / "python")]
        install += ["--only-binary", ":all:", "-r", str(source / "requirements.txt")]
        return dest, _python_env(scratch), [["uv", "venv", "--no-config", str(venv)], install]
    if step.manager == "npm":
        project = dest / "project"
        env = {"npm_config_cache": str(scratch), "npm_config_update_notifier": "false"}
        npm = ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--git=/usr/bin/git"]
        return project, env, [npm]
    manifest = source / "Cargo.toml"
    env = {"CARGO_HOME": str(_cargo_home(dest.parent))}
    return dest, env, [["cargo", "fetch", "--locked", "--manifest-path", str(manifest)]]


def _modules_target(tree: Path, step: Step) -> Path:
    """Where ``node_modules`` is mounted; a link or a file there is refused."""
    target = tree / step.folder / "node_modules"
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise PrepareError(f"{step.folder or '.'}/node_modules is not a plain folder")
    folder = (tree / step.folder).resolve()
    if not folder.is_relative_to(tree.resolve()):
        raise PrepareError(f"{step.folder} lies outside the checkout")
    target.mkdir(exist_ok=True)
    return target


async def _install(step: Step, tree: Path, dest: Path, box: PrepareBox, socket: Path) -> None:
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, mode=0o700)
    cwd, env, commands = _commands(step, tree, dest)
    if step.manager == "npm":
        cwd.mkdir()
        for name in step.inputs:
            shutil.copyfile(_inside(tree, name), cwd / PurePosixPath(name).name)
    mounts = [Mount(tree), Mount(dest, writable=True)]
    if step.manager == "cargo":
        _cargo_home(dest.parent).mkdir(mode=0o700, exist_ok=True)
        mounts.append(Mount(_cargo_home(dest.parent), writable=True))
    async with box(mounts, env, socket) as executor:
        for argv in commands:
            result = await executor.run(argv, cwd, _TIMEOUT)
            if result.timed_out or result.exit_code != 0:
                why = (
                    "timed out" if result.timed_out else _last_line(result.stderr or result.stdout)
                )
                raise PrepareError(f"{' '.join(argv[:2])} in {step.folder or '.'}: {why}")
    shutil.rmtree(dest / ".cache", ignore_errors=True)
    (dest / _DONE).touch()


async def prepare(steps: Sequence[Step], tree: Path, cache: Path, box: PrepareBox) -> Prepared:
    """Installs what ``steps`` name below ``cache``, or reuses an earlier install."""
    env: dict[str, str] = {}
    mounts: list[Mount] = []
    notes: list[str] = []
    pending = [s for s in steps if not (cache / f"{s.manager}-{s.key[:24]}" / _DONE).is_file()]
    if pending:
        with tempfile.TemporaryDirectory(prefix="qg-proxy-") as folder:
            socket = Path(folder) / "proxy.sock"
            proxy = AllowlistProxy(socket)
            await proxy.start()
            try:
                for step in pending:
                    dest = cache / f"{step.manager}-{step.key[:24]}"
                    try:
                        await _install(step, tree, dest, box, socket)
                    except PrepareError as error:
                        shutil.rmtree(dest, ignore_errors=True)
                        refused = ", ".join(dict.fromkeys(proxy.refused))
                        raise PrepareError(
                            f"{error}" + (f" (refused: {refused})" if refused else "")
                        ) from error
            finally:
                await proxy.stop()
    for step in steps:
        dest = cache / f"{step.manager}-{step.key[:24]}"
        where = step.folder or "."
        if step.manager in ("uv", "pip"):
            if "VIRTUAL_ENV" in env:
                notes.append(f"prepare: one Python environment per run; {where} is not used")
                continue
            env["VIRTUAL_ENV"] = str(dest / "venv")
            mounts.append(Mount(dest))
        elif step.manager == "npm":
            modules = dest / "project" / "node_modules"
            modules.mkdir(exist_ok=True)  # npm makes none for a project without dependencies
            mounts.append(Mount(modules, target=_modules_target(tree, step)))
        elif "CARGO_HOME" not in env:
            env["CARGO_HOME"] = str(_cargo_home(cache))
            mounts.append(Mount(_cargo_home(cache)))
    for step in steps:
        notes.append(f"prepare: {step.manager} in {step.folder or '.'}")
    return Prepared(env, tuple(mounts), tuple(notes))


def _last_line(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1][:300] if lines else "no output"
