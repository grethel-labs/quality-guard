from dataclasses import replace

from quality_guard.findings import Finding, fingerprint, with_fingerprints

FINDING = Finding("ruff", "F401", "a.py", 3, "unused")


def test_fingerprint_survives_line_shift() -> None:
    before = ["", "", "import os  "]
    after = ["# new", "", "", "import   os"]
    assert fingerprint(FINDING, before, 0) == fingerprint(replace(FINDING, line=4), after, 0)


def test_fingerprint_differs_by_occurrence_and_rule() -> None:
    lines = ["", "", "import os"]
    assert fingerprint(FINDING, lines, 0) != fingerprint(FINDING, lines, 1)
    assert fingerprint(FINDING, lines, 0) != fingerprint(replace(FINDING, rule="F402"), lines, 0)


def test_equal_lines_get_their_own_fingerprint_in_input_order() -> None:
    lines = ["import os", "import os"]
    second, first = replace(FINDING, line=2), replace(FINDING, line=1)
    out = with_fingerprints([second, first], lambda _: lines)
    assert [f.line for f in out] == [2, 1]
    assert out[0].fingerprint == fingerprint(second, lines, 1)
    assert out[1].fingerprint == fingerprint(first, lines, 0)


def test_line_outside_the_file_does_not_fail() -> None:
    [out] = with_fingerprints([replace(FINDING, line=99)], lambda _: [])
    assert len(out.fingerprint) == 64
