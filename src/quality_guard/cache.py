"""Remember what a tool found in a file, as long as nothing relevant changed."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from quality_guard.findings import Finding


def cache_key(tool_version: str, config_hash: str, file_hash: str) -> str:
    joined = "\0".join((tool_version, config_hash, file_hash))
    return hashlib.sha256(joined.encode()).hexdigest()


class ResultCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"

    def get(self, key: str) -> list[Finding] | None:
        try:
            entries = json.loads(self._path(key).read_text(encoding="utf-8"))
            return [Finding(**entry) for entry in entries]
        except (OSError, ValueError, TypeError):
            return None

    def put(self, key: str, findings: Sequence[Finding]) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        partial.write_text(json.dumps([asdict(f) for f in findings]), encoding="utf-8")
        partial.replace(path)
