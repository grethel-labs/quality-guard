"""Which files a checkout has, what they are written in and which part they belong to."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from quality_guard.rules.repofile import Part, RepoFile

HEAD_BYTES = 8192

LANGUAGES: Mapping[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".sh": "shell",
    ".bash": "shell",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".md": "markdown",
    ".toml": "toml",
    ".json": "json",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".j2": "jinja",
    ".jinja": "jinja",
    ".jinja2": "jinja",
    ".sql": "sql",
    ".dockerfile": "dockerfile",
}

_SERVER_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+(?:fastapi|flask|django|aiohttp|starlette)\b", re.MULTILINE
)


@dataclass(frozen=True)
class PartFiles:
    part: Part
    suggested: bool  # the kind was guessed, not declared
    files: tuple[str, ...]


def git_command() -> str:
    """The full path of Git, so that nothing in a checkout can stand in for it."""
    found = shutil.which("git")
    if not found:
        raise FileNotFoundError("git is not installed")
    return found


@dataclass(frozen=True)
class Listing:
    files: list[str]  # text files the tools can read
    unreadable: list[str]  # source files no tool can read: not UTF-8, or with NUL bytes
    tracked: list[str]  # every name Git tracks, links and binary files included


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _unreadable_source(name: str, path: Path) -> bool:
    if not _is_utf8(name.encode("utf-8", "surrogateescape")):
        return True  # several tools crash on such a name
    content = path.read_bytes()
    if not language_of(name, content[:HEAD_BYTES]):
        return False
    return b"\0" in content or not _is_utf8(content)


def list_files(checkout: Path) -> list[str]:
    """Tracked text files of a Git checkout; links and binary files are left out."""
    return split_files(checkout).files


def split_files(checkout: Path) -> Listing:
    """Sort the tracked files of a Git checkout. Links are never followed."""
    output = subprocess.run(
        [git_command(), "-c", "core.fsmonitor=false", "ls-files", "-z"],
        cwd=checkout,
        check=True,
        capture_output=True,
    ).stdout
    names = [raw.decode("utf-8", "surrogateescape") for raw in output.split(b"\0") if raw]
    return sort_files(checkout, names)


def sort_files(checkout: Path, tracked: Sequence[str]) -> Listing:
    """Sort names given by a caller. Nothing outside the checkout is read; links are skipped."""
    root = checkout.resolve()
    files: list[str] = []
    unreadable: list[str] = []
    kept: list[str] = []
    for name in tracked:
        pure = PurePosixPath(name)
        if not name or pure.is_absolute() or ".." in pure.parts or str(pure) != name:
            continue
        path = root / name
        kept.append(name)
        # resolve() differs when the file or one of its folders is a link.
        if path.resolve() != path or not path.is_file():
            continue
        if _unreadable_source(name, path):
            unreadable.append(name)
        elif b"\0" not in read_head(path):
            files.append(name)
    return Listing(sorted(files), sorted(unreadable), sorted(kept))


def read_head(path: Path) -> bytes:
    with path.open("rb") as stream:
        return stream.read(HEAD_BYTES)


def language_of(path: str, head: bytes) -> str | None:
    pure = PurePosixPath(path)
    suffix = pure.suffix.lower()
    if path.startswith(".github/workflows/") and suffix in (".yml", ".yaml"):
        return "github-actions"
    named_so = pure.name.split(".")[0] in ("Dockerfile", "Containerfile")
    if named_so and suffix not in LANGUAGES:
        return "dockerfile"
    if suffix:
        return LANGUAGES.get(suffix)
    return _from_shebang(head)


def _from_shebang(head: bytes) -> str | None:
    if not head.startswith(b"#!"):
        return None
    words = head[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
    for word in words:
        name = word.rsplit("/", 1)[-1]
        if name in ("sh", "bash", "dash"):
            return "shell"
        if re.fullmatch(r"python[0-9.]*", name):
            return "python"
    return None


def part_languages(part: PartFiles, head: Callable[[str], bytes]) -> dict[str, str]:
    """The language of every file of a part that has one."""
    languages = {}
    for name in part.files:
        # Only files without a suffix need to be opened.
        first = b"" if PurePosixPath(name).suffix else head(name)
        language = language_of(name, first)
        if language:
            languages[name] = language
    if "python" in languages.values():
        for name, language in languages.items():
            if language == "html" and "templates" in PurePosixPath(name).parts[:-1]:
                languages[name] = "jinja"
    return languages


def suggest_kind(files: Sequence[str], read: Callable[[str], str]) -> str:
    """Guess the kind of code from the files of a part, named relative to the part."""
    names = set(files)
    if "package.json" in names and _is_web_app(read("package.json")):
        return "web-app"
    if names & {"Dockerfile", "Containerfile"} and any(
        name.endswith(".py") and _SERVER_IMPORT.search(read(name)) for name in files
    ):
        return "service"
    if "pyproject.toml" in names and _has_scripts(read("pyproject.toml")):
        return "cli"
    return "library"


def _is_web_app(text: str) -> bool:
    try:
        data = json.loads(text)
        wanted = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
    except (ValueError, AttributeError, TypeError):
        return False
    return bool({"vite", "react"} & set(wanted))


def _has_scripts(text: str) -> bool:
    try:
        project = tomllib.loads(text).get("project", {})
    except tomllib.TOMLDecodeError:
        return False
    return isinstance(project, dict) and bool(project.get("scripts"))


def assign_parts(
    files: Sequence[str],
    repo: RepoFile | None,
    read: Callable[[str], str] = lambda _: "",
) -> list[PartFiles]:
    """Give every file to the declared part with the longest matching folder.

    Files outside every declared part form the root part, whose kind is guessed.
    """
    declared = {part.path: part for part in (repo.parts if repo else [])}
    by_length = sorted(declared, key=len, reverse=True)
    grouped: dict[str, list[str]] = {}
    for name in files:
        prefix = next((path for path in by_length if name.startswith(path)), "")
        grouped.setdefault(prefix, []).append(name)
    result = []
    for prefix in sorted(grouped):
        members = tuple(grouped[prefix])
        part = declared.get(prefix)
        if part:
            result.append(PartFiles(part, False, members))
        else:
            kind = suggest_kind(members, read)
            result.append(PartFiles(Part(path=prefix, kind=kind), True, members))
    return result
