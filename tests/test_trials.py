from quality_guard.adapters.registry import ADAPTERS, TRIALS
from quality_guard.findings import Finding
from quality_guard.scan import ScanResult
from quality_guard.trials import TrialComparison, compare_trials


def finding(tool: str, line: int) -> Finding:
    return Finding(tool, "r", "a.sh", line, "m")


def test_trials_are_compared_by_place() -> None:
    result = ScanResult(
        findings=(finding("old", 1), finding("old", 2), finding("old", 3), finding("other", 4)),
        trial_findings=(finding("new", 1), finding("new", 1), finding("new", 4)),
        overrides=(),
        suggested_parts=(),
        tools={"old": "1", "new": "2"},
        notes=(),
        seconds=0.0,
    )
    assert compare_trials(result, {"new": "old"}) == [TrialComparison("new", "old", 1, 1, 2)]


def test_a_trial_that_did_not_run_is_left_out() -> None:
    result = ScanResult((finding("old", 1),), (), (), (), {"old": "1"}, (), 0.0)
    assert compare_trials(result, {"new": "old"}) == []


def test_every_trial_and_its_counterpart_are_registered() -> None:
    names = {adapter.name for adapter in ADAPTERS}
    assert TRIALS
    assert set(TRIALS) | set(TRIALS.values()) <= names
