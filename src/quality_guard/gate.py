"""Whether a run passes. Pure decisions, plus reading the baseline."""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from quality_guard.findings import Finding
from quality_guard.sarif import FINGERPRINT_KEY


class GateSetting(StrEnum):
    NEW_FINDINGS = "new-findings"
    TOUCHED_FILES_CLEAN = "touched-files-clean"
    ALL_CLEAN = "all-clean"


class BaselineError(ValueError):
    """The baseline cannot be used."""


@dataclass(frozen=True)
class GateResult:
    passed: bool
    failing: tuple[Finding, ...]


def decide_gate(
    findings: Sequence[Finding],
    setting: GateSetting,
    changed: Collection[str] | None,
    baseline: Collection[str] | None,
) -> GateResult:
    """Pick the findings that fail the run. Only errors count.

    ``changed`` is ``None`` in a full run. A finding about the repository as a whole
    counts as touched by every change.
    """
    errors = [f for f in findings if f.level == "error"]
    if setting is GateSetting.NEW_FINDINGS:
        if baseline is None:
            raise ValueError("baseline required for the gate 'new-findings'")
        errors = [f for f in errors if f.fingerprint not in baseline]
    elif setting is GateSetting.TOUCHED_FILES_CLEAN and changed is not None:
        errors = [f for f in errors if not f.path or f.path in changed]
    return GateResult(not errors, tuple(errors))


def load_baseline(path: Path) -> frozenset[str]:
    """The fingerprints of a SARIF file written by an earlier run."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        return frozenset(
            result["partialFingerprints"][FINGERPRINT_KEY]
            for run in document["runs"]
            for result in run["results"]
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise BaselineError(f"{path}: not a baseline written by quality-guard") from error
