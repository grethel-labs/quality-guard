from pathlib import Path

from quality_guard.adapters.base import RunUnit
from quality_guard.adapters.tsc import Tsc


def unit(root: Path) -> RunUnit:
    return RunUnit(root, "", ("a.ts",), {"tsc": {}}, root, root)


def test_tsc_is_left_out_when_dependencies_are_not_installed(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"dependencies": {"react": "19"}}')
    assert Tsc().skip_reason(unit(tmp_path)) == "dependencies of the part are not installed"
    (tmp_path / "node_modules").mkdir()
    assert Tsc().skip_reason(unit(tmp_path)) is None


def test_tsc_runs_without_a_package_file(tmp_path: Path) -> None:
    assert Tsc().skip_reason(unit(tmp_path)) is None
