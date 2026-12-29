"""The weekly note that upstream has a newer Trivy than tools.lock: it says so and changes
nothing."""

import sys
import tomllib
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import trivy_watch

ROOT = Path(__file__).parent.parent
VERSION = tomllib.loads((ROOT / "tools.lock").read_text())["tools"]["trivy"]["version"]


def test_the_pinned_version_is_the_one_of_the_tool_lock() -> None:
    assert trivy_watch.pinned() == VERSION


def test_only_a_later_release_counts() -> None:
    assert trivy_watch.newer("v99.0.0", VERSION) == "99.0.0"
    assert trivy_watch.newer(f"v{VERSION}", VERSION) is None
    assert trivy_watch.newer("v0.9.0", VERSION) is None
    with pytest.raises(ValueError, match="not a release tag"):
        trivy_watch.newer("nightly", VERSION)


def test_a_release_is_reported_once() -> None:
    title = trivy_watch.title("99.0.0")
    assert trivy_watch.wanted(title, [])
    assert not trivy_watch.wanted(title, [{"title": title}])


def test_the_watch_may_only_open_issues() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "trivy-release.yml").read_text())
    job = workflow["jobs"]["watch"]
    assert workflow["permissions"] == {"contents": "read"}
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    assert "trivy_watch.py" in job["steps"][-1]["run"]
