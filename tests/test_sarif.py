import json
from pathlib import Path
from typing import Any

import jsonschema

from quality_guard.findings import Finding
from quality_guard.sarif import parse_sarif, to_sarif

SCHEMA = Path(__file__).parent / "fixtures" / "sarif-2.1.0.json"


def validate(document: dict[str, Any]) -> None:
    jsonschema.validate(document, json.loads(SCHEMA.read_text()))


def document_with(uri: str, **result: Any) -> dict[str, Any]:
    location = {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": 2}}}
    return {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "x"}},
                "results": [
                    {"ruleId": "R", "message": {"text": "m"}, "locations": [location], **result}
                ],
            }
        ],
    }


def test_sarif_is_valid_and_round_trips(tmp_path: Path) -> None:
    finding = Finding(
        "ruff", "F401", "src/a b#.py", 3, "unused", end_line=4, fixable=True, fingerprint="ab"
    )
    document = to_sarif([finding], {"ruff": "0.14.0"})
    validate(document)
    assert parse_sarif(document, "ruff", tmp_path) == [
        Finding("ruff", "F401", "src/a b#.py", 3, "unused", end_line=4, fingerprint="ab")
    ]


def test_every_tool_gets_a_run_with_its_version() -> None:
    document = to_sarif([Finding("house", "house/x", "", 0, "m")], {"typos": "1.0"})
    validate(document)
    drivers = [run["tool"]["driver"] for run in document["runs"]]
    assert [(d["name"], d.get("version")) for d in drivers] == [("house", None), ("typos", "1.0")]


def test_absolute_file_uri_inside_root_becomes_relative(tmp_path: Path) -> None:
    [finding] = parse_sarif(document_with(f"file://{tmp_path}/a%20b.py"), "x", tmp_path)
    assert (finding.path, finding.line, finding.level) == ("a b.py", 2, "warning")


def test_paths_outside_root_are_dropped(tmp_path: Path) -> None:
    assert parse_sarif(document_with("file:///etc/passwd"), "x", tmp_path) == []
    assert parse_sarif(document_with("../x.py"), "x", tmp_path) == []


def test_level_comes_from_the_rule_when_the_result_has_none(tmp_path: Path) -> None:
    document = document_with("a.py")
    document["runs"][0]["tool"]["driver"]["rules"] = [
        {"id": "R", "defaultConfiguration": {"level": "error"}}
    ]
    assert parse_sarif(document, "x", tmp_path)[0].level == "error"


def test_result_suppressed_in_the_source_is_left_out(tmp_path: Path) -> None:
    document = document_with("a.py", suppressions=[{"kind": "inSource"}])
    assert parse_sarif(document, "x", tmp_path) == []


def test_result_without_a_location_is_kept(tmp_path: Path) -> None:
    document = document_with("a.py")
    del document["runs"][0]["results"][0]["locations"]
    [finding] = parse_sarif(document, "x", tmp_path)
    assert (finding.path, finding.line) == ("", 0)
