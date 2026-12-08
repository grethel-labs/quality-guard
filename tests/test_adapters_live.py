import json
from pathlib import Path

import jsonschema
import pytest

from adapter_harness import FIXTURES, PLACEHOLDERS, expectation, run_adapter_fixture
from quality_guard.adapters.registry import ADAPTERS
from quality_guard.sarif import to_sarif

pytestmark = pytest.mark.tools

SCHEMA = json.loads((Path(__file__).parent / "fixtures" / "sarif-2.1.0.json").read_text())


@pytest.mark.parametrize("name", sorted(adapter.name for adapter in ADAPTERS))
async def test_adapter_finds_what_its_fixture_says(name: str, tmp_path: Path) -> None:
    fixture = FIXTURES / name
    assert fixture.is_dir(), f"adapter '{name}' has no fixture"
    adapter = next(a for a in ADAPTERS if a.name == name)
    expected = expectation(fixture)

    result = await run_adapter_fixture(adapter, fixture, tmp_path)

    # Suppressions are a check of the core, not of the tool.
    found = [f for f in result.findings if f.tool == name]
    seen = {(f.rule, f.path, f.line, f.fixable) for f in found}
    for entry in expected["findings"]:
        wanted = (entry["rule"], entry["path"], entry["line"], entry.get("fixable", False))
        assert wanted in seen, f"missing {wanted}; found {sorted(seen)}"
    for entry in expected.get("absent", []):
        assert not [
            f for f in found if f.path == entry["path"] and entry.get("rule", f.rule) == f.rule
        ], f"{entry} should not be reported"
    assert result.tools[name]
    jsonschema.validate(to_sarif(result.findings, result.tools), SCHEMA)


async def test_a_secret_is_never_repeated_in_the_report(tmp_path: Path) -> None:
    adapter = next(a for a in ADAPTERS if a.name == "kingfisher")
    result = await run_adapter_fixture(adapter, FIXTURES / "kingfisher", tmp_path)
    report = json.dumps(to_sarif(result.findings, result.tools))
    assert result.findings
    assert PLACEHOLDERS["@@GITHUB_TOKEN@@"] not in report
