from pathlib import Path

from quality_guard.adapters.base import RunUnit
from quality_guard.adapters.clippy import Clippy


def unit(root: Path) -> RunUnit:
    return RunUnit(root, "", ("src/lib.rs",), {"clippy": {}}, root, root)


def test_clippy_is_left_out_when_cargo_would_write_into_the_checkout(tmp_path: Path) -> None:
    assert Clippy().skip_reason(unit(tmp_path)) == "no Cargo.toml in this part"
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    assert Clippy().skip_reason(unit(tmp_path)) == "no Cargo.lock; commit it to have clippy run"
    (tmp_path / "Cargo.lock").write_text("")
    assert Clippy().skip_reason(unit(tmp_path)) is None
