"""Which dependencies a repository needs for analysis, and how they are installed."""

import contextlib
import os
from collections.abc import AsyncGenerator, Mapping, Sequence
from pathlib import Path

import pytest

from fakes import FakeExecutor
from quality_guard.execute import ProcessResult
from quality_guard.runner.prepare import PrepareBox, PrepareError, Step, plan_steps, prepare
from quality_guard.runner.sandbox import Mount

FILES = {
    "pyproject.toml": "[project]\nname = 'a'\n",
    "uv.lock": "version = 1\n",
    "tools/requirements.txt": "ruff==1\n",
    "web/package.json": "{}\n",
    "web/package-lock.json": "{}\n",
    "crates/x/Cargo.toml": "[package]\n",
    "crates/x/Cargo.lock": "version = 4\n",
    "docs/README.md": "# docs\n",
}


def write(tree: Path, files: Mapping[str, str]) -> list[str]:
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)
    return sorted(files)


def managers(steps: Sequence[Step]) -> list[tuple[str, str]]:
    return [(step.manager, step.folder) for step in steps]


def test_each_lock_file_gives_one_step(tmp_path: Path) -> None:
    tracked = write(tmp_path, FILES)
    assert managers(plan_steps(tmp_path, tracked, salt="img")) == [
        ("uv", ""),
        ("cargo", "crates/x"),
        ("pip", "tools"),
        ("npm", "web"),
    ]


def test_requirements_next_to_a_uv_lock_are_left_to_uv(tmp_path: Path) -> None:
    tracked = write(tmp_path, {"uv.lock": "", "pyproject.toml": "", "requirements.txt": ""})
    assert managers(plan_steps(tmp_path, tracked, salt="img")) == [("uv", "")]


def test_without_a_lock_file_there_is_no_step(tmp_path: Path) -> None:
    tracked = write(tmp_path, {"package.json": "{}", "Cargo.toml": "", "pyproject.toml": ""})
    assert plan_steps(tmp_path, tracked, salt="img") == []


def test_files_that_are_not_tracked_or_lie_in_node_modules_give_no_step(tmp_path: Path) -> None:
    write(tmp_path, {"web/node_modules/x/package-lock.json": "{}", "uv.lock": ""})
    assert plan_steps(tmp_path, ["web/node_modules/x/package-lock.json"], salt="i") == []


def test_the_key_follows_lock_manifest_config_and_image(tmp_path: Path) -> None:
    tracked = write(tmp_path, FILES)
    keys = {s.manager: s.key for s in plan_steps(tmp_path, tracked, salt="img")}
    (tmp_path / "web" / ".npmrc").write_text("registry=https://registry.npmjs.org/\n")
    changed = plan_steps(tmp_path, [*tracked, "web/.npmrc"], salt="img")
    assert {s.manager: s.key for s in changed}["npm"] != keys["npm"]
    assert {s.manager: s.key for s in changed}["uv"] == keys["uv"]
    other_image = plan_steps(tmp_path, tracked, salt="img2")
    assert {s.key for s in other_image}.isdisjoint(keys.values())


@pytest.mark.parametrize(
    ("name", "target"),
    [("uv.lock", "/dev/zero"), ("web/package.json", "/etc/hostname"), ("web", "/etc")],
)
def test_lock_files_and_manifests_that_lead_out_of_the_checkout_are_refused(
    tmp_path: Path, name: str, target: str
) -> None:
    tree = tmp_path / "tree"
    files = {"pyproject.toml": "", "uv.lock": "", "web/package.json": "{}"}
    tracked = write(tree, {**files, "web/package-lock.json": "{}"})
    link = tree / name
    if link.is_dir():
        for child in link.iterdir():
            child.unlink()
        link.rmdir()
    else:
        link.unlink()
    os.symlink(target, link)
    with pytest.raises(PrepareError, match="not a file in the checkout"):
        plan_steps(tree, tracked, salt="i")


def test_a_link_to_a_file_inside_the_checkout_is_followed(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tracked = write(tree, {"pyproject.toml": "", "shared/uv.lock": "version = 1\n"})
    os.symlink("shared/uv.lock", tree / "uv.lock")
    assert managers(plan_steps(tree, [*tracked, "uv.lock"], salt="i")) == [("uv", "")]


class Box(FakeExecutor):
    """Records commands; can fail one, and writes what the package manager would."""

    def __init__(self, fail: str = "", modules: bool = True) -> None:
        super().__init__()
        self.seen: list[tuple[list[str], Path, dict[str, str], list[Mount]]] = []
        self.fail = fail
        self.modules = modules
        self.env: dict[str, str] = {}
        self.mounts: list[Mount] = []

    async def run(self, argv: Sequence[str], cwd: Path, timeout: float) -> ProcessResult:
        self.seen.append((list(argv), cwd, dict(self.env), list(self.mounts)))
        if self.fail and self.fail in argv:
            return ProcessResult(1, "", "no such package\n")
        if argv[:2] == ["npm", "ci"] and self.modules:
            (cwd / "node_modules").mkdir()
        return ProcessResult(0, "", "")


def opener(box: Box) -> PrepareBox:
    @contextlib.asynccontextmanager
    async def open_box(
        mounts: Sequence[Mount], env: Mapping[str, str], relay: Path
    ) -> AsyncGenerator[Box]:
        assert relay.exists()
        box.env, box.mounts = dict(env), list(mounts)
        yield box

    return open_box


async def test_prepare_runs_each_manager_and_hands_on_its_result(tmp_path: Path) -> None:
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    steps = plan_steps(tree, write(tree, FILES), salt="img")
    box = Box()
    prepared = await prepare(steps, tree, cache, opener(box))
    commands = [call[0][:2] for call in box.seen]
    assert commands == [
        ["uv", "sync"],
        ["cargo", "fetch"],
        ["uv", "venv"],
        ["uv", "pip"],
        ["npm", "ci"],
    ]
    sync = next(c for c in box.seen if c[0][:2] == ["uv", "sync"])
    assert {"--frozen", "--no-install-project", "--no-build", "--no-config"} <= set(sync[0])
    assert sync[1] == tree
    assert sync[2]["UV_PYTHON_DOWNLOADS"] == "never"
    npm = next(c for c in box.seen if c[0][:2] == ["npm", "ci"])
    assert {"--ignore-scripts", "--no-audit", "--no-fund"} <= set(npm[0])
    assert not npm[1].is_relative_to(tree)
    cargo = next(c for c in box.seen if c[0][:2] == ["cargo", "fetch"])
    assert "--locked" in cargo[0]
    assert not cargo[1].is_relative_to(tree)
    assert all(Mount(tree) in call[3] for call in box.seen)
    assert prepared.env["VIRTUAL_ENV"].startswith(str(cache))
    assert prepared.env["CARGO_HOME"].startswith(str(cache))
    modules = next(m for m in prepared.mounts if m.target == tree / "web" / "node_modules")
    assert not modules.writable
    assert (tree / "web" / "node_modules").is_dir()


async def test_a_second_run_reuses_what_was_installed(tmp_path: Path) -> None:
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    steps = plan_steps(tree, write(tree, FILES), salt="img")
    await prepare(steps, tree, cache, opener(Box()))
    again = Box()
    prepared = await prepare(steps, tree, cache, opener(again))
    assert again.seen == []
    assert "VIRTUAL_ENV" in prepared.env


async def test_a_failed_step_is_an_error_and_is_not_kept(tmp_path: Path) -> None:
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    tracked = write(tree, {"web/package.json": "{}", "web/package-lock.json": "{}"})
    steps = plan_steps(tree, tracked, salt="i")
    with pytest.raises(PrepareError, match=r"npm ci .*no such package"):
        await prepare(steps, tree, cache, opener(Box(fail="ci")))
    box = Box()
    await prepare(steps, tree, cache, opener(box))
    assert [c[0][:2] for c in box.seen] == [["npm", "ci"]]


async def test_an_npm_project_without_dependencies_still_gets_a_folder_to_mount(
    tmp_path: Path,
) -> None:
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    tracked = write(tree, {"package.json": "{}", "package-lock.json": "{}"})
    prepared = await prepare(
        plan_steps(tree, tracked, salt="i"), tree, cache, opener(Box(modules=False))
    )
    [modules] = prepared.mounts
    assert modules.source.is_dir()


async def test_a_linked_node_modules_in_the_repository_is_refused(tmp_path: Path) -> None:
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    tracked = write(tree, {"web/package.json": "{}", "web/package-lock.json": "{}"})
    os.symlink("/etc", tree / "web" / "node_modules")
    steps = plan_steps(tree, tracked, salt="i")
    with pytest.raises(PrepareError, match="node_modules"):
        await prepare(steps, tree, cache, opener(Box()))
