"""tools.lock is the one list of versions; the other files have to agree with it."""

import json
import re
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
LOCK = tomllib.loads((ROOT / "tools.lock").read_text())["tools"]
TOOLS_DIR = ROOT / "container" / "tools"


def of_source(source: str) -> dict[str, Any]:
    return {name: tool for name, tool in LOCK.items() if tool["source"] == source}


def test_every_python_tool_is_pinned_with_hashes() -> None:
    text = (TOOLS_DIR / "python" / "requirements.txt").read_text()
    for name, tool in of_source("pypi").items():
        package = tool.get("package", name)
        assert re.search(rf"^{package}=={re.escape(tool['version'])} \\\n\s+--hash=", text, re.M), (
            package
        )


def test_every_node_tool_is_pinned_exactly() -> None:
    manifest = json.loads((TOOLS_DIR / "node" / "package.json").read_text())
    wanted = {tool.get("package", name): tool["version"] for name, tool in of_source("npm").items()}
    assert manifest["dependencies"] == wanted
    assert (TOOLS_DIR / "node" / "package-lock.json").exists()


def test_every_download_has_a_checksum() -> None:
    for name, tool in of_source("release").items():
        assert re.fullmatch(r"[0-9a-f]{64}", tool["sha256"]), name
        assert tool["url"].startswith("https://github.com/"), name
        assert tool["version"] in tool["url"], name


def test_a_signer_is_the_release_workflow_of_the_pinned_version() -> None:
    signed = {name: tool for name, tool in of_source("release").items() if "signed_by" in tool}
    assert "trivy" in signed
    for name, tool in signed.items():
        repository = tool["url"].split("/releases/")[0]
        assert tool["signed_by"].startswith(f"{repository}/.github/workflows/"), name
        assert tool["signed_by"].endswith(f"@refs/tags/v{tool['version']}"), name


def test_image_tools_name_their_base_image_by_digest() -> None:
    containerfile = (TOOLS_DIR / "Containerfile").read_text()
    images = re.findall(r"^FROM (\S+)", containerfile, re.M)
    assert images
    assert all("@sha256:" in image for image in images)
    for tool in of_source("image").values():
        assert tool["version"] in containerfile
