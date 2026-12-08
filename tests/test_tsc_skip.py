from pathlib import Path

from quality_guard.adapters.base import RunUnit
from quality_guard.adapters.tsc import Tsc


def unit(root: Path) -> RunUnit:
    return RunUnit(root, "", ("a.ts",), {"tsc": {}}, root, root)


def test_tsc_is_left_out_when_dependencies_are_not_installed(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"dependencies": {"react": "19"}}')
    assert Tsc().skip_reason(unit(tmp_path)) == "dependencies of the repository are not installed"
    (tmp_path / "node_modules").mkdir()
    assert Tsc().skip_reason(unit(tmp_path)) is None


def test_tsc_runs_without_a_package_file(tmp_path: Path) -> None:
    assert Tsc().skip_reason(unit(tmp_path)) is None


def test_a_package_file_below_the_part_is_found(tmp_path: Path) -> None:
    (tmp_path / "web" / "src").mkdir(parents=True)
    (tmp_path / "web" / "package.json").write_text('{"devDependencies": {"vite": "8"}}')
    below = RunUnit(tmp_path, "", ("web/src/a.ts",), {"tsc": {}}, tmp_path, tmp_path)
    assert Tsc().skip_reason(below) == "dependencies of web/ are not installed"
    (tmp_path / "web" / "node_modules").mkdir()
    assert Tsc().skip_reason(below) is None


async def test_types_of_installed_packages_are_found(tmp_path: Path) -> None:
    # The configuration lives outside the checkout; node_modules has to be reachable there.
    root, config = tmp_path / "repo", tmp_path / "config"
    (root / "web" / "node_modules").mkdir(parents=True)
    config.mkdir()
    (root / "web" / "package.json").write_text("{}")
    unit = RunUnit(root, "", ("web/a.ts",), {"tsc": {}}, config, root)
    Tsc().render(unit)
    assert (config / "node_modules").resolve() == (root / "web" / "node_modules").resolve()
