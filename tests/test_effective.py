from pathlib import Path

import pytest

from quality_guard.rules.effective import effective_rules
from quality_guard.rules.house import ConfigError, HouseRules
from quality_guard.rules.repofile import RepoFile, load_repo_file


def repo_with(house: HouseRules, checkout: Path, text: str) -> RepoFile | None:
    (checkout / ".quality-guard.yaml").write_text(text)
    return load_repo_file(checkout, house)


def test_layers_apply_in_order(house: HouseRules) -> None:
    rules = effective_rules(house, None, kind="service", language="python")
    assert rules["ruff"]["mccabe"]["max-complexity"] == 10
    assert rules["typos"]["enabled"] is True
    assert rules["house"] == {"gate": "new-findings", "kind": "service"}


def test_unknown_kind_and_language_add_nothing(house: HouseRules) -> None:
    assert effective_rules(house, None, "library", "")["typos"]["enabled"] is True


def test_repo_override_wins(house: HouseRules, tmp_path: Path) -> None:
    repo = repo_with(
        house,
        tmp_path,
        "override:\n- path: ruff.mccabe.max-complexity\n  value: 15\n  reason: parser\n",
    )
    rules = effective_rules(house, repo, "service", "python")
    assert rules["ruff"]["mccabe"]["max-complexity"] == 15


def test_override_on_missing_path_is_config_error(house: HouseRules, tmp_path: Path) -> None:
    repo = repo_with(
        house, tmp_path, "override:\n- path: ruff.nope.deeper\n  value: 1\n  reason: r\n"
    )
    with pytest.raises(ConfigError, match=r"override\[0\]: .*ruff\.nope"):
        effective_rules(house, repo, "service", "python")


def test_override_of_another_language_is_skipped(house: HouseRules, tmp_path: Path) -> None:
    repo = repo_with(
        house,
        tmp_path,
        "override:\n- path: ruff.mccabe.max-complexity\n  value: 15\n  reason: parser\n",
    )
    assert "ruff" not in effective_rules(house, repo, "service", "shell")
