from pathlib import Path

import pytest

from quality_guard.rules.house import ConfigError, HouseRules, load_house


def test_loads_all_layers(house: HouseRules) -> None:
    assert house.house["typos"]["enabled"] is True
    assert set(house.kinds) == {"service", "web-app"}
    assert house.languages["python"]["ruff"]["mccabe"]["max-complexity"] == 10


def test_directory_without_house_yaml_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"house\.yaml"):
        load_house(tmp_path)


def test_broken_layer_names_the_file(tmp_path: Path) -> None:
    (tmp_path / "house.yaml").write_text("a: [\n")
    with pytest.raises(ConfigError, match=r"house\.yaml"):
        load_house(tmp_path)


def test_layer_that_is_no_map_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "house.yaml").write_text("- a\n")
    with pytest.raises(ConfigError, match=r"house\.yaml: .*map"):
        load_house(tmp_path)
