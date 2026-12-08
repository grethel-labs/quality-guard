"""The one file a repository may carry: its parts and where it differs from the house."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from quality_guard.globs import matches
from quality_guard.rules.house import ConfigError, HouseRules, read_yaml_map
from quality_guard.rules.merge import UNSET, Override

REPO_FILE = ".quality-guard.yaml"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Part(_Model):
    """A folder of the repository and the kind of code it holds. ``""`` is the root."""

    path: str
    kind: str

    @field_validator("path")
    @classmethod
    def _inside_the_repository(cls, value: str) -> str:
        pure = PurePosixPath(value)
        if pure.is_absolute() or ".." in pure.parts:
            raise ValueError("path has to stay inside the repository")
        return "" if pure.parts == () else f"{pure.as_posix()}/"


class Exclusion(_Model):
    """Paths left out of the scan. ``path`` is a file, a folder or a pattern."""

    path: str
    reason: str

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason must not be blank")
        return value.strip()

    def covers(self, name: str) -> bool:
        pattern = self.path.rstrip("/")
        return matches(name, pattern) or matches(name, f"{pattern}/**")


class OverrideEntry(_Model):
    path: str
    reason: str
    value: Any = None
    add: list[Any] = []
    remove: list[Any] = []

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason must not be blank")
        return value.strip()

    @model_validator(mode="after")
    def _one_kind_of_change(self) -> Self:
        sets = "value" in self.model_fields_set
        edits = bool(self.add or self.remove)
        if sets == edits:
            raise ValueError("exactly one of value, add/remove")
        return self

    def to_override(self) -> Override:
        value = self.value if "value" in self.model_fields_set else UNSET
        return Override(self.path, self.reason, value, tuple(self.add), tuple(self.remove))


class RepoFile(_Model):
    parts: list[Part] = []
    override: list[OverrideEntry] = []
    exclude: list[Exclusion] = []

    def excludes(self, name: str) -> bool:
        return any(entry.covers(name) for entry in self.exclude)


def _describe(error: ValidationError) -> str:
    """The first problem as ``entry: problem``, with the entry written like ``override[0]``."""
    first = error.errors()[0]
    entry = ""
    rest: list[str] = []
    for item in first["loc"]:
        if isinstance(item, int) and not rest:
            entry += f"[{item}]"
        elif not entry:
            entry = str(item)
        else:
            rest.append(str(item))
    problem = first["msg"].removeprefix("Value error, ")
    if rest:
        problem = f"{'.'.join(rest)}: {problem}"
    return f"{entry}: {problem}"


def load_repo_file(checkout: Path, house: HouseRules) -> RepoFile | None:
    """Read and check the repository file; ``None`` if there is none."""
    path = checkout / REPO_FILE
    if path.is_symlink():
        raise ConfigError(f"{REPO_FILE}: must be a file, not a link")
    if not path.exists():
        return None
    try:
        repo = RepoFile.model_validate(read_yaml_map(path, REPO_FILE))
    except ValidationError as error:
        raise ConfigError(f"{REPO_FILE}: {_describe(error)}") from error
    for index, part in enumerate(repo.parts):
        if part.kind not in house.kinds:
            raise ConfigError(f"{REPO_FILE}: parts[{index}]: unknown kind '{part.kind}'")
    sections = {key for layer in house.layers() for key in layer}
    for index, entry in enumerate(repo.override):
        section = entry.path.split(".")[0]
        if section not in sections:
            raise ConfigError(f"{REPO_FILE}: override[{index}]: no rule '{section}' in the house")
    return repo
