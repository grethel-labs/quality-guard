import pytest

from quality_guard.suppressions import find_suppressions


def test_noqa_is_a_finding() -> None:
    [finding] = find_suppressions("a.py", "x = 1\nimport os  # noqa: F401\n", "python", ())
    assert (finding.rule, finding.line, finding.tool) == ("house/suppression", 2, "house")
    assert "ruff" in finding.message


def test_allowed_code_passes() -> None:
    assert find_suppressions("a.py", "import os  # noqa: F401\n", "python", ("ruff:F401",)) == []


def test_every_code_has_to_be_allowed() -> None:
    assert find_suppressions("a.py", "x  # noqa: F401,E501\n", "python", ("ruff:F401",))


def test_marker_without_codes_needs_a_wildcard() -> None:
    assert find_suppressions("a.py", "x  # noqa\n", "python", ("ruff:F401",))
    assert find_suppressions("a.py", "x  # noqa\n", "python", ("ruff:*",)) == []


def test_wildcard_allows_tool() -> None:
    text = "# shellcheck disable=SC2086\n"
    assert find_suppressions("a.sh", text, "shell", ("shellcheck:*",)) == []


def test_a_secret_scanner_marker_counts_anywhere_on_a_line() -> None:
    # kingfisher does not tell code from comment, so neither do we.
    assert find_suppressions("a.py", "s = 'kingfisher:" + "ignore'\n", "python", ())


@pytest.mark.parametrize(
    ("language", "line", "tool"),
    [
        ("python", "x = f()  # type: ignore[arg-type]", "ty"),
        ("python", "x = f()  # ty: ignore", "ty"),
        ("typescript", "// oxlint-disable-next-line no-console", "oxlint"),
        ("javascript", "/* eslint-disable */", "oxlint"),
        ("css", "/* biome-ignore lint: x */", "biome"),
        ("typescript", "// @ts-expect-error", "tsc"),
        ("rust", "#[allow(dead_code)]", "clippy"),
        ("rust", "#![allow(clippy::pedantic)]", "clippy"),
        ("c", "int x; // NOLINTNEXTLINE(bugprone-x)", "clang-tidy"),
        ("dockerfile", "# hadolint ignore=DL3008", "hadolint"),
        ("markdown", "<!-- rumdl-disable MD013 -->", "rumdl"),
        ("markdown", "<!-- markdownlint-disable -->", "rumdl"),
        ("yaml", "# yamllint disable-line", "yamllint"),
        ("github-actions", "x: y # zizmor: ignore[unpinned-uses]", "zizmor"),
        ("toml", "# typos: ignore", "typos"),
        ("json", '"k": "v" // kingfisher:' + "ignore", "kingfisher"),
    ],
)
def test_markers_are_known(language: str, line: str, tool: str) -> None:
    [finding] = find_suppressions("f", f"{line}\n", language, ())
    assert tool in finding.message


def test_marker_of_another_language_does_not_count() -> None:
    assert find_suppressions("a.md", "Use `# noqa` sparingly.\n", "markdown", ()) == []


@pytest.mark.parametrize(
    ("language", "line", "tool"),
    [
        ("python", "x = 1  # ast-grep-ignore", "ast-grep"),
        ("typescript", "// ast-grep-ignore: no-any", "ast-grep"),
        ("python", "# fmt: off", "ruff-format"),
        ("rust", "#[rustfmt::skip]", "rustfmt"),
        ("c", "// clang-format off", "clang-format"),
        ("jinja", "{# djlint:off H006 #}", "djlint"),
        ("html", "<!-- html-validate-disable-next void -->", "html-validate"),
        ("css", "/* prettier-ignore */", "biome-format"),
        ("sql", "select 1 -- noqa: LT01", "sqruff"),
    ],
)
def test_further_markers(language: str, line: str, tool: str) -> None:
    [finding] = find_suppressions("f", f"{line}\n", language, ())
    assert tool in finding.message


def test_fallow_marker() -> None:
    [finding] = find_suppressions("a.ts", "// fallow-ignore-next-line\n", "typescript", ())
    assert "fallow" in finding.message


def test_rust_expect_is_a_suppression_too() -> None:
    [finding] = find_suppressions("a.rs", "#[expect(clippy::ptr_arg)]\n", "rust", ())
    assert "clippy" in finding.message


def test_python_markers_count_only_in_comments() -> None:
    text = 'a = "# noqa"\nb = r"""\n# type: ignore\n"""\nc = 1  # noqa\n'
    assert [f.line for f in find_suppressions("a.py", text, "python", ())] == [5]


def test_python_that_does_not_parse_is_still_searched() -> None:
    text = 'x = (\n"""\ny = 1  # noqa\n'
    assert [f.line for f in find_suppressions("a.py", text, "python", ())] == [3]


def test_markdown_code_is_not_a_suppression() -> None:
    marker = "<!-- rumdl-disable -->"
    text = f"```text\n{marker}\n```\nUse `{marker}` to ...\n~~~\n{marker}\n~~~\n{marker}\n"
    assert [f.line for f in find_suppressions("a.md", text, "markdown", ())] == [8]
