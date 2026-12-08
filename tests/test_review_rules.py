"""Findings of the final review: overrides, crashes, file names and the seed."""

from pathlib import Path

import pytest

from fakes import FakeAdapter, FakeExecutor
from git_repo import GitRepo
from quality_guard import cli
from quality_guard.adapters.registry import ADAPTERS
from quality_guard.detect import language_of
from quality_guard.rules.effective import effective_rules
from quality_guard.rules.house import ConfigError, HouseRules, load_house
from quality_guard.rules.repofile import RepoFile
from quality_guard.scan import Mode, ScanError, scan

SEED = Path(__file__).parent.parent / "examples" / "house-rules"


def house_with(tmp_path: Path, text: str) -> HouseRules:
    (tmp_path / "house.yaml").write_text(text)
    return load_house(tmp_path)


def overriding(path: str, value: object) -> RepoFile:
    return RepoFile.model_validate(
        {"override": [{"path": path, "value": value, "reason": "because"}]}
    )


HOUSE = """
oxlint: {rules: {}}
html-validate: {extends: ["html-validate:recommended"]}
clang-tidy: {flags: ["-std=c17"]}
sqruff: {dialect: ansi}
house: {gate: all-clean}
"""


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("oxlint.jsPlugins", ["./evil.js"]),
        ("oxlint.extends", ["./other.json"]),
        ("oxlint.overrides", [{"files": ["*"], "jsPlugins": ["./evil.js"]}]),
        ("oxlint", {"jsPlugins": ["./evil.js"]}),
        ("html-validate.plugins", ["/work/evil.js"]),
        ("html-validate.extends", ["./evil.js"]),
        ("html-validate.transform", {".*": "./evil.js"}),
        ("html-validate.elements", ["./evil.js"]),
        ("clang-tidy.flags", ["-fplugin=/work/evil.so"]),
        ("clang-tidy.ExtraArgs", ["-Xclang", "-load"]),
        ("sqruff.templater", "python"),
        ("sqruff.library_path", "lib"),
    ],
)
def test_a_repository_cannot_make_a_tool_load_its_code(
    tmp_path: Path, path: str, value: object
) -> None:
    house = house_with(tmp_path, HOUSE)
    with pytest.raises(ConfigError, match="only the house rules may set this"):
        effective_rules(house, overriding(path, value), "")


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("html-validate.extends", ["html-validate:a11y"]),
        ("clang-tidy.flags", ["-std=c11", "-DX=1", "-Iinclude"]),
        ("oxlint.rules", {"no-eval": "off"}),
    ],
)
def test_ordinary_overrides_still_work(tmp_path: Path, path: str, value: object) -> None:
    effective_rules(house_with(tmp_path, HOUSE), overriding(path, value), "")


@pytest.mark.parametrize("path", ["house.suppressions.alow", "house.gat"])
def test_a_mistyped_setting_of_quality_guard_is_named(tmp_path: Path, path: str) -> None:
    with pytest.raises(ConfigError, match=r"no setting|no section"):
        effective_rules(house_with(tmp_path, HOUSE), overriding(path, ["x"]), "")


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("typos", "extend-word"),
        ("shellcheck", "severity"),
        ("jscpd", "threshold"),
        ("clippy", "forbid"),
        ("tsc", "include"),
        ("zizmor", "persona"),
        ("kingfisher", "exclude"),
        ("taplo", "rule"),
    ],
)
def test_adapters_that_pick_settings_know_which(name: str, key: str) -> None:
    keys = next(a for a in ADAPTERS if a.name == name).keys
    assert keys is not None
    assert key not in keys


@pytest.mark.parametrize("section", ["a: {lost: 1}", "a: {level: warn}"])
async def test_a_setting_without_effect_stops_the_scan(
    git_repo: GitRepo, tmp_path: Path, section: str
) -> None:
    class Picks(FakeAdapter):
        keys: frozenset[str] | None = frozenset({"kept"})

    git_repo.write("x.py", "x\n")
    git_repo.commit()
    rules = tmp_path / "rules"
    rules.mkdir()
    house = house_with(rules, f"{section}\n")
    with pytest.raises(ScanError, match=r"no effect|level"):
        await scan(git_repo.path, house, Mode.FULL, FakeExecutor(), adapters=[Picks()], trials={})


def test_any_crash_is_exit_2_not_findings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def boom(path: Path) -> HouseRules:
        raise RecursionError("too deep")

    monkeypatch.setattr(cli, "load_house", boom)
    assert cli.main(["scan", str(tmp_path), "--house", str(tmp_path)]) == 2
    assert "RecursionError" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "language"),
    [
        ("Dockerfile.prod", "dockerfile"),
        ("deploy/Containerfile.dev", "dockerfile"),
        ("Dockerfile.md", "markdown"),
        ("Dockerfile.j2", "jinja"),
    ],
)
def test_dockerfiles_with_a_suffix(name: str, language: str) -> None:
    assert language_of(name, b"") == language


def test_the_seed_asks_for_vite_types_only_in_web_apps() -> None:
    house = load_house(SEED)
    library = effective_rules(house, None, "library", "typescript")
    web = effective_rules(house, None, "web-app", "typescript")
    assert "types" not in library["tsc"]["compilerOptions"]
    assert web["tsc"]["compilerOptions"]["types"] == ["vite/client"]
