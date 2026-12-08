from pathlib import Path

from quality_guard.cache import ResultCache, cache_key
from quality_guard.findings import Finding


def test_stores_and_reads(tmp_path: Path) -> None:
    cache = ResultCache(tmp_path)
    key = cache_key("1.0", "config", "file")
    assert cache.get(key) is None
    cache.put(key, [Finding("a", "R", "a.py", 1, "m", level="warning", fixable=True)])
    assert cache.get(key) == [Finding("a", "R", "a.py", 1, "m", level="warning", fixable=True)]


def test_a_clean_file_is_remembered_as_clean(tmp_path: Path) -> None:
    cache = ResultCache(tmp_path)
    cache.put(cache_key("1", "c", "f"), [])
    assert cache.get(cache_key("1", "c", "f")) == []


def test_broken_entry_is_a_miss(tmp_path: Path) -> None:
    cache = ResultCache(tmp_path)
    key = cache_key("1", "c", "f")
    cache.put(key, [])
    next(tmp_path.rglob("*.json")).write_text('[{"nope": 1}]')
    assert cache.get(key) is None


def test_key_depends_on_every_part() -> None:
    keys = {cache_key("1", "c", "f"), cache_key("2", "c", "f"), cache_key("1", "d", "f")}
    assert len(keys) == 3
