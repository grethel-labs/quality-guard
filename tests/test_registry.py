from adapter_harness import FIXTURES
from quality_guard.adapters.registry import ADAPTERS


def test_names_are_unique_and_every_adapter_has_a_fixture() -> None:
    names = [adapter.name for adapter in ADAPTERS]
    assert len(names) == len(set(names))
    assert {path.name for path in FIXTURES.iterdir()} == set(names)
