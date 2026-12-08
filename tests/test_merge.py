import pytest

from quality_guard.rules.merge import Override, RuleError, apply_override, merge


def test_maps_merge_scalars_and_lists_replace() -> None:
    base = {"ruff": {"select": ["E"], "mccabe": {"max-complexity": 10}}}
    layer = {"ruff": {"select": ["F"], "mccabe": {"max-complexity": 12}}}
    assert merge(base, layer) == {"ruff": {"select": ["F"], "mccabe": {"max-complexity": 12}}}


def test_override_value() -> None:
    out = apply_override(
        {"ruff": {"mccabe": {"max-complexity": 10}}},
        Override("ruff.mccabe.max-complexity", "parser", value=15),
    )
    assert out["ruff"]["mccabe"]["max-complexity"] == 15


def test_override_add_and_remove_keep_order_without_duplicates() -> None:
    override = Override("patterns", "cli", add=("c.yml", "a.yml"), remove=("b.yml",))
    assert apply_override({"patterns": ["a.yml", "b.yml"]}, override)["patterns"] == [
        "a.yml",
        "c.yml",
    ]


def test_override_unknown_path_is_an_error() -> None:
    with pytest.raises(RuleError, match=r"ruff\.nope"):
        apply_override({"ruff": {}}, Override("ruff.nope.deeper", "x", value=1))


def test_override_may_create_a_new_leaf_under_an_existing_map() -> None:
    out = apply_override({"ruff": {}}, Override("ruff.line-length", "x", value=120))
    assert out == {"ruff": {"line-length": 120}}


def test_override_add_on_a_value_that_is_no_list_is_an_error() -> None:
    with pytest.raises(RuleError, match=r"ruff\.line-length"):
        apply_override({"ruff": {"line-length": 100}}, Override("ruff.line-length", "x", add=(1,)))


def test_override_value_may_be_false_or_null() -> None:
    assert apply_override({"a": {"b": True}}, Override("a.b", "x", value=False)) == {
        "a": {"b": False}
    }
    assert apply_override({"a": {"b": 1}}, Override("a.b", "x", value=None)) == {"a": {"b": None}}


def test_inputs_are_not_mutated() -> None:
    base = {"a": {"b": [1]}}
    merged = merge(base, {"a": {"c": 2}})
    merged["a"]["b"].append(3)
    apply_override(base, Override("a.b", "x", add=(2,)))
    assert base == {"a": {"b": [1]}}
