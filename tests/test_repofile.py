import re
from pathlib import Path

import pytest

from quality_guard.rules.house import ConfigError, HouseRules
from quality_guard.rules.repofile import load_repo_file


def write(checkout: Path, text: str) -> None:
    (checkout / ".quality-guard.yaml").write_text(text)


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("parts:\n- path: src/\n  kind: nope\n", "parts[0]: unknown kind 'nope'"),
        ("parts:\n- path: ../x\n  kind: service\n", "parts[0]: path"),
        ("override:\n- path: ruff.select\n  value: []\n", "override[0]: reason"),
        ("override:\n- path: ruff.select\n  value: []\n  reason: '  '\n", "override[0]: reason"),
        ("parts: 3\n", "parts"),
        (
            "override:\n- path: ruff.x\n  value: 1\n  add: [1]\n  reason: r\n",
            "override[0]: exactly one of value, add/remove",
        ),
        ("override:\n- path: ruff.x\n  reason: r\n", "override[0]: exactly one of value"),
        ("override:\n- path: rufff.x\n  value: 1\n  reason: r\n", "override[0]: no rule 'rufff'"),
        ("unknown: 1\n", "unknown"),
        ("- 1\n", "map"),
    ],
)
def test_bad_repo_file_names_file_and_entry(
    house: HouseRules, tmp_path: Path, text: str, needle: str
) -> None:
    write(tmp_path, text)
    pattern = re.escape(".quality-guard.yaml: ") + ".*" + re.escape(needle)
    with pytest.raises(ConfigError, match=pattern):
        load_repo_file(tmp_path, house)


def test_no_repo_file_is_none(house: HouseRules, tmp_path: Path) -> None:
    assert load_repo_file(tmp_path, house) is None


def test_unsafe_yaml_is_rejected(house: HouseRules, tmp_path: Path) -> None:
    write(tmp_path, "parts: !!python/object/apply:os.system ['true']\n")
    with pytest.raises(ConfigError):
        load_repo_file(tmp_path, house)


def test_link_instead_of_a_file_is_rejected(house: HouseRules, tmp_path: Path) -> None:
    (tmp_path / ".quality-guard.yaml").symlink_to("/etc/passwd")
    with pytest.raises(ConfigError, match="link"):
        load_repo_file(tmp_path, house)


def test_part_paths_are_normalised(house: HouseRules, tmp_path: Path) -> None:
    write(tmp_path, "parts:\n- path: src\n  kind: service\n- path: .\n  kind: web-app\n")
    repo = load_repo_file(tmp_path, house)
    assert repo is not None
    assert [part.path for part in repo.parts] == ["src/", ""]


def test_empty_file_is_an_empty_repo_file(house: HouseRules, tmp_path: Path) -> None:
    write(tmp_path, "")
    repo = load_repo_file(tmp_path, house)
    assert repo is not None
    assert repo.parts == []
