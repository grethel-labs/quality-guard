"""Installing dependencies for real: Podman, the tools image and the package registries."""

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from quality_guard.adapters.registry import ADAPTERS
from quality_guard.rules.house import load_house
from quality_guard.runner.job import ToolsConfig
from quality_guard.runner.prepare import plan_steps, prepare
from quality_guard.runner.proxy import AllowlistProxy
from quality_guard.runner.sandbox import Limits, Mount, Sandbox
from quality_guard.scan import Mode, scan, scratch_folders

pytestmark = [pytest.mark.podman, pytest.mark.network]

IMAGE = os.environ.get("TOOLS_IMAGE", "localhost/quality-guard-tools:dev")
LIMITS = Limits(cgroups=os.environ.get("QG_CGROUPS", "1") != "0")
FIXTURE = Path(__file__).parent / "fixtures" / "prepare" / "repo"
HOUSE = Path(__file__).parent / "fixtures" / "prepare" / "house"
TRACKED = sorted(str(p.relative_to(FIXTURE)) for p in FIXTURE.rglob("*") if p.is_file())


async def test_dependencies_are_installed_and_the_type_checkers_resolve_them(
    tmp_path: Path,
) -> None:
    tree = tmp_path / "checkout"
    shutil.copytree(FIXTURE, tree)
    tools = ToolsConfig(image=IMAGE, limits=LIMITS, cache=tmp_path / "cache")
    steps = plan_steps(tree, TRACKED, salt=IMAGE)
    assert [(s.manager, s.folder) for s in steps] == [("uv", ""), ("npm", "web")]
    prepared = await prepare(steps, tree, tmp_path / "cache", tools.open_sandbox)
    config, output = scratch_folders(tmp_path / "scratch")
    mounts = [Mount(tree), Mount(HOUSE), Mount(config), Mount(output, writable=True)]
    checkers = [a for a in ADAPTERS if a.name in ("ty", "tsc")]
    async with tools.open_sandbox([*mounts, *prepared.mounts], prepared.env) as box:
        result = await scan(
            tree,
            load_house(HOUSE),
            Mode.FULL,
            box,
            adapters=checkers,
            trials={},
            tracked=TRACKED,
            scratch=tmp_path / "scratch",
        )
    assert {"ty", "tsc"} <= set(result.tools), result.notes
    unresolved = [f for f in result.findings if f.tool in ("ty", "tsc")]
    assert unresolved == [], unresolved


async def test_a_host_off_the_list_is_refused(tmp_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qg-proxy-") as folder:
        socket = Path(folder) / "proxy.sock"
        proxy = AllowlistProxy(socket)
        await proxy.start()
        try:
            async with Sandbox(IMAGE, [], {}, LIMITS, relay=socket) as box:
                code = "import urllib.request as u; u.urlopen('https://example.com', timeout=20)"
                refused = await box.run(["python", "-c", code], Path("/tmp"), 60)
                allowed = await box.run(
                    ["python", "-c", code.replace("example.com", "pypi.org/simple/six/")],
                    Path("/tmp"),
                    60,
                )
        finally:
            await proxy.stop()
    assert refused.exit_code != 0
    assert "403" in refused.stderr
    assert proxy.refused == ["example.com:443"]
    assert allowed.exit_code == 0, allowed.stderr
