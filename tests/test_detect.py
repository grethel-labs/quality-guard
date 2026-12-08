import pytest

from git_repo import GitRepo
from quality_guard.detect import (
    PartFiles,
    assign_parts,
    language_of,
    list_files,
    part_languages,
    suggest_kind,
)
from quality_guard.rules.repofile import Part, RepoFile


def test_longest_prefix_wins() -> None:
    repo = RepoFile(
        parts=[Part(path="src/", kind="service"), Part(path="src/web/", kind="web-app")]
    )
    parts = assign_parts(["src/a.py", "src/web/b.ts", "README.md"], repo)
    assert {p.part.path: p.files for p in parts} == {
        "src/": ("src/a.py",),
        "src/web/": ("src/web/b.ts",),
        "": ("README.md",),
    }
    assert [p.suggested for p in parts if p.part.path] == [False, False]


def test_without_repo_file_everything_is_one_suggested_part() -> None:
    [part] = assign_parts(["pyproject.toml", "src/x.py"], None)
    assert part.suggested
    assert part.part.path == ""
    assert part.part.kind == "library"


def test_declared_root_part_is_not_suggested() -> None:
    [part] = assign_parts(["a.py"], RepoFile(parts=[Part(path="", kind="cli")]))
    assert not part.suggested


def test_a_folder_name_prefix_is_not_a_match() -> None:
    repo = RepoFile(parts=[Part(path="src", kind="service")])
    parts = assign_parts(["srcx/a.py"], repo)
    assert [p.part.path for p in parts] == [""]


def test_binary_and_symlink_and_spaces(git_repo: GitRepo) -> None:
    git_repo.write("a b.py", "x = 1\n")
    git_repo.write_bytes("img.bin", b"\x00\x01")
    git_repo.symlink("link.py", "/etc/passwd")
    git_repo.commit()
    assert list_files(git_repo.path) == ["a b.py"]


def test_deleted_files_and_folders_that_became_links_are_left_out(git_repo: GitRepo) -> None:
    git_repo.write("gone.py", "x\n")
    git_repo.write("dir/passwd", "x\n")
    git_repo.commit()
    (git_repo.path / "gone.py").unlink()
    (git_repo.path / "dir/passwd").unlink()
    (git_repo.path / "dir").rmdir()
    git_repo.symlink("dir", "/etc")
    assert list_files(git_repo.path) == []


@pytest.mark.parametrize(
    ("path", "head", "language"),
    [
        (".github/workflows/ci.yml", b"", "github-actions"),
        ("x.yml", b"", "yaml"),
        ("sub/.github/workflows/ci.yml", b"", "yaml"),
        ("Containerfile", b"", "dockerfile"),
        ("app.Dockerfile", b"", "dockerfile"),
        ("bin/tool", b"#!/usr/bin/env bash\n", "shell"),
        ("bin/tool", b"#!/usr/bin/python3\n", "python"),
        ("bin/tool", b"#!/usr/bin/env -S uv run python\n", "python"),
        ("bin/tool", b"#!/usr/bin/env fish\n", None),
        ("t/page.j2", b"", "jinja"),
        ("A.TS", b"", "typescript"),
        ("x.weird", b"", None),
    ],
)
def test_language_of(path: str, head: bytes, language: str | None) -> None:
    assert language_of(path, head) == language


def test_html_templates_next_to_python_are_jinja() -> None:
    part = PartFiles(
        Part(path="", kind="service"), True, ("app.py", "templates/a.html", "site/b.html")
    )
    assert part_languages(part, lambda _: b"") == {
        "app.py": "python",
        "templates/a.html": "jinja",
        "site/b.html": "html",
    }


def test_html_templates_without_python_stay_html() -> None:
    part = PartFiles(Part(path="", kind="web-app"), True, ("templates/a.html",))
    assert part_languages(part, lambda _: b"") == {"templates/a.html": "html"}


@pytest.mark.parametrize(
    ("files", "kind"),
    [
        ({"pyproject.toml": "[project]\n[project.scripts]\nx = 'a:b'\n"}, "cli"),
        ({"pyproject.toml": "[project]\nname = 'x'\n"}, "library"),
        (
            {
                "Dockerfile": "FROM python",
                "pyproject.toml": "[project.scripts]\nx = 'a:b'\n",
                "src/app.py": "from fastapi import FastAPI\n",
            },
            "service",
        ),
        ({"package.json": '{"devDependencies": {"vite": "7"}}'}, "web-app"),
        ({"package.json": "not json", "pyproject.toml": "also ["}, "library"),
        ({}, "library"),
    ],
)
def test_suggest_kind(files: dict[str, str], kind: str) -> None:
    assert suggest_kind(list(files), files.__getitem__) == kind
