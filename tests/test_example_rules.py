from pathlib import Path

from quality_guard.detect import LANGUAGES
from quality_guard.rules.house import load_house

HOUSE = Path(__file__).parent.parent / "examples" / "house-rules"


def test_the_seed_covers_every_language_and_names_existing_patterns() -> None:
    house = load_house(HOUSE)
    assert set(house.languages) == {*LANGUAGES.values(), "github-actions"}
    assert set(house.kinds) == {"service", "web-app", "library", "cli", "infra", "docs"}
    patterns = [p for layer in house.layers() for p in layer.get("patterns", [])]
    assert len(patterns) >= 10
    assert all((HOUSE / p).is_file() for p in patterns)
