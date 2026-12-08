import pytest

from quality_guard.layout import check_layout
from quality_guard.rules.house import ConfigError


def report(files: list[str], **rules: object) -> list[tuple[str, str]]:
    return [(f.rule, f.path) for f in check_layout(files, {"layout": rules})]


def test_required_files_and_patterns() -> None:
    files = ["README.md", ".github/workflows/ci.yml"]
    assert report(files, required=["README.md", "LICENSE", ".github/workflows/*.yml"]) == [
        ("layout/required", "LICENSE")
    ]


def test_forbidden_files() -> None:
    assert report(["a/.DS_Store", ".env", "b.py"], forbidden=["**/.DS_Store", ".env"]) == [
        ("layout/forbidden", ".env"),
        ("layout/forbidden", "a/.DS_Store"),
    ]


@pytest.mark.parametrize(
    ("style", "good", "bad"),
    [
        ("snake", ["a/my_mod.py", "__init__.py", "_x.py"], "a/MyMod.py"),
        ("kebab", ["my-page.ts", "x.test.ts"], "my_page.ts"),
        ("camel", ["myPage.ts"], "MyPage.ts"),
        ("pascal", ["MyPage.tsx"], "myPage.tsx"),
        (["kebab", "pascal"], ["a-b.ts", "AbC.ts"], "a_b.ts"),
    ],
)
def test_name_styles(style: object, good: list[str], bad: str) -> None:
    names = [{"files": "**/*", "style": style}]
    assert report([*good, bad], names=names) == [("layout/name", bad)]


def test_max_depth() -> None:
    assert report(["a/b/c.py", "a/b/c/d.py"], **{"max-depth": 3}) == [
        ("layout/depth", "a/b/c/d.py")
    ]


def test_no_layout_rules_no_findings() -> None:
    assert check_layout(["X Y"], {}) == []
    assert check_layout(["X Y"], {"layout": {"enabled": False, "required": ["z"]}}) == []


@pytest.mark.parametrize(
    "rules",
    [{"names": [{"files": "**/*", "style": "nope"}]}, {"required": "README.md"}, {"typo": 1}],
)
def test_bad_layout_rules_are_a_config_error(rules: dict[str, object]) -> None:
    with pytest.raises(ConfigError, match="layout"):
        check_layout([], {"layout": rules})


def test_recommended_files_only_warn() -> None:
    rules = {"layout": {"required": ["LICENSE"], "recommended": ["CHANGELOG.md"]}}
    assert [(f.path, f.level) for f in check_layout([], rules)] == [
        ("LICENSE", "error"),
        ("CHANGELOG.md", "warning"),
    ]
