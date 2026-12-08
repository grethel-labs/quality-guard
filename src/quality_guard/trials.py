"""How a tool on trial compares with the established one: which places each reports."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from quality_guard.scan import ScanResult


@dataclass(frozen=True)
class TrialComparison:
    trial: str
    established: str
    both: int
    only_trial: int
    only_established: int


def compare_trials(result: ScanResult, trials: Mapping[str, str]) -> list[TrialComparison]:
    """One row per trial that ran. Places are (path, line)."""
    found = (*result.findings, *result.trial_findings)

    def places(tool: str) -> set[tuple[str, int]]:
        return {(f.path, f.line) for f in found if f.tool == tool}

    rows = []
    for trial, established in sorted(trials.items()):
        if trial not in result.tools:
            continue
        new, old = places(trial), places(established)
        row = TrialComparison(trial, established, len(new & old), len(new - old), len(old - new))
        rows.append(row)
    return rows
