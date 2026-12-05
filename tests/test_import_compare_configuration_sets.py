from types import SimpleNamespace

import pytest

from services.import_compare.configuration_sets import (
    add_configuration_set,
    configuration_combinations,
    get_configuration_set,
    list_configuration_sets,
    remove_configuration_set,
)


LONG = (
    "Product Prefix\tFeature\tFeature Description\tFeature Code\tValue\tValue Code\n"
    "ABC\tDesk Type\tDesk Type\tDT\tFixed\tF\n"
    "ABC\tDesk Type\tDesk Type\tDT\tHeight adjustable\tH\n"
    "ABC\tLeg Type\tLeg Type\tLT\tFour leg\t4L\n"
)


def test_configuration_sets_are_separate_per_base_and_name():
    snap = SimpleNamespace(import_compare_configuration_sets=[])
    first = add_configuration_set(snap, "ABC", "Standard", LONG, source_sheet="Standard Product")
    second = add_configuration_set(snap, "ABC", "With tray", LONG.replace("ABC", "ABC2"))
    other = add_configuration_set(snap, "XYZ", "Standard", LONG.replace("ABC", "XYZ"))

    assert len(list_configuration_sets(snap, "ABC")) == 2
    assert len(list_configuration_sets(snap, "XYZ")) == 1
    assert get_configuration_set(snap, first["id"])["source_sheet"] == "Standard Product"
    assert first["id"] != second["id"] != other["id"]


def test_duplicate_name_is_rejected_only_within_same_base():
    snap = SimpleNamespace(import_compare_configuration_sets=[])
    add_configuration_set(snap, "ABC", "Standard", LONG)
    with pytest.raises(ValueError, match="already exists"):
        add_configuration_set(snap, "ABC", "standard", LONG)
    assert add_configuration_set(snap, "XYZ", "Standard", LONG)


@pytest.mark.parametrize(
    "base,name,text",
    [("", "Set", LONG), ("ABC", "", LONG), ("ABC", "Set", "not tabular data")],
)
def test_invalid_configuration_set_is_not_stored(base, name, text):
    snap = SimpleNamespace(import_compare_configuration_sets=[])
    with pytest.raises(ValueError):
        add_configuration_set(snap, base, name, text)
    assert snap.import_compare_configuration_sets == []


def test_remove_configuration_set_removes_only_requested_id():
    snap = SimpleNamespace(import_compare_configuration_sets=[])
    first = add_configuration_set(snap, "ABC", "One", LONG)
    second = add_configuration_set(snap, "ABC", "Two", LONG)
    assert remove_configuration_set(snap, first["id"])
    assert get_configuration_set(snap, first["id"]) is None
    assert get_configuration_set(snap, second["id"]) is not None
    assert not remove_configuration_set(snap, "missing")



WIDE = (
    "Product Prefix\\tVersion\\tProduct Description\\tProduct\\tDesk Type\\tLeg Type\\tNotes\\n"
    "ABC\\tV1\\tDesk\\tDesk\\tFixed\\tFour leg\\t\\n"
    "\\t\\t\\t\\tHeight adjustable\\tT-leg\\t\\n"
    "ABC2\\tV2\\tDesk 2\\tDesk 2\\tFixed\\tT-leg\\t\\n"
)


def test_wide_configuration_set_preserves_actual_row_combinations():
    snap = SimpleNamespace(import_compare_configuration_sets=[])
    entry = add_configuration_set(snap, "ABC", "Wide set", WIDE)
    combinations = configuration_combinations(entry)

    assert len(combinations) == 3
    assert combinations[0]["selections"]["Desk Type"]["description"] == "Fixed"
    assert combinations[1]["selections"]["Desk Type"]["description"] == "Height adjustable"
    assert combinations[1]["selections"]["Leg Type"]["description"] == "T-leg"
    assert combinations[2]["product_prefix"] == "ABC2"


def test_long_layout_does_not_invent_row_combinations():
    snap = SimpleNamespace(import_compare_configuration_sets=[])
    entry = add_configuration_set(snap, "ABC", "Long set", LONG)
    assert configuration_combinations(entry) == []
