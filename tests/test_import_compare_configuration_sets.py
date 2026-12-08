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
    "Product Prefix\tVersion\tProduct Description\tProduct\tDesk Type\tLeg Type\tNotes\n"
    "ABC\tV1\tDesk\tDesk\tFixed\tFour leg\t\n"
    "\t\t\t\tHeight adjustable\tT-leg\t\n"
    "ABC2\tV2\tDesk 2\tDesk 2\tFixed\tT-leg\t\n"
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



def test_long_set_analysis_is_explicitly_insufficient():
    from services.import_compare.configuration_sets import analyse_configuration_set

    snap = SimpleNamespace(import_compare_configuration_sets=[])
    entry = add_configuration_set(snap, "ABC", "Long", LONG)
    result = analyse_configuration_set(snap, entry["id"])
    assert result["analysis_status"] == "Needs row-wise configuration data"
    assert result["dependencies"] == []
    assert result["review"][0]["kind"] == "insufficient_evidence"


def test_analysis_blocks_unresolved_property_mapping_without_partial_inference(monkeypatch):
    from models.property import Property
    from models.property_value import PropertyValue
    from services.import_compare import matcher
    from services.import_compare.configuration_sets import analyse_configuration_set

    snap = SimpleNamespace(
        import_compare_configuration_sets=[],
        properties=[Property(id="p1", name="Desk Type", values=[
            PropertyValue(id="v1", property_id="p1", value="Fixed", code="F")
        ])],
    )
    # Keep this a focused mapping test: provide a controlled Base Article scope
    # while avoiding a full class-creation/article snapshot fixture.
    monkeypatch.setattr(matcher, "base_scope", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        matcher, "pdm_properties_for_scope",
        lambda snapshot, _scope: matcher.pdm_properties_all(snapshot),
    )
    entry = add_configuration_set(snap, "ABC", "Wide", WIDE)
    result = analyse_configuration_set(
        snap, entry["id"], base_article_entries=[("article-1", "ABC")])
    assert result["analysis_status"] == "Needs mapping review"
    assert result["dependencies"] == []
    assert any(item["kind"] == "property_mapping" for item in result["review"])
    assert snap.properties[0].values[0].id == "v1"


def test_analysis_requires_explicit_base_article_scope():
    from models.property import Property
    from models.property_value import PropertyValue
    from services.import_compare.configuration_sets import analyse_configuration_set

    snap = SimpleNamespace(
        import_compare_configuration_sets=[],
        properties=[Property(id="p1", name="Desk Type", values=[
            PropertyValue(id="v1", property_id="p1", value="Fixed", code="F")
        ])],
    )
    entry = add_configuration_set(snap, "ABC", "Wide", WIDE)
    result = analyse_configuration_set(snap, entry["id"])
    assert result["analysis_status"] == "Needs Base Article scope"
    assert result["dependencies"] == []
    assert result["review"][0]["kind"] == "base_article_scope"


def test_identical_dependencies_consolidate_only_after_independent_set_analysis():
    from services.import_compare.configuration_sets import consolidated_configuration_dependencies

    snap = SimpleNamespace(import_compare_configuration_sets=[
        {
            "id": "set-1", "analysis_status": "Analysed",
            "dependencies": [{
                "dependent_id": "child", "value_ids": ["x"],
                "conditions": [{"parent_id": "parent", "value_ids": ["a"]}],
                "base_article": "ABC", "set_id": "set-1",
            }],
        },
        {
            "id": "set-2", "analysis_status": "Analysed",
            "dependencies": [{
                "dependent_id": "child", "value_ids": ["x"],
                "conditions": [{"parent_id": "parent", "value_ids": ["a"]}],
                "base_article": "ABC", "set_id": "set-2",
            }],
        },
        {
            "id": "set-3", "analysis_status": "Not analysed",
            "dependencies": [{
                "dependent_id": "child", "value_ids": ["x"],
                "conditions": [{"parent_id": "parent", "value_ids": ["b"]}],
                "base_article": "ABC", "set_id": "set-3",
            }],
        },
    ])
    result = consolidated_configuration_dependencies(snap)
    assert len(result["dependencies"]) == 1
    assert result["dependencies"][0]["source_sets"] == ["set-1", "set-2"]
    assert result["conflicts"] == []



def test_conflicting_conditions_for_same_dependent_value_are_flagged():
    from services.import_compare.configuration_sets import consolidated_configuration_dependencies

    snap = SimpleNamespace(import_compare_configuration_sets=[
        {
            "id": "set-a", "analysis_status": "Analysed",
            "dependencies": [{
                "dependent_id": "child", "value_ids": ["x", "y"],
                "conditions": [{"parent_id": "parent", "value_ids": ["a"]}],
                "base_article": "ABC", "set_id": "set-a",
            }],
        },
        {
            "id": "set-b", "analysis_status": "Analysed",
            "dependencies": [{
                "dependent_id": "child", "value_ids": ["x"],
                "conditions": [{"parent_id": "parent", "value_ids": ["b"]}],
                "base_article": "ABC", "set_id": "set-b",
            }],
        },
    ])
    result = consolidated_configuration_dependencies(snap)
    assert len(result["conflicts"]) == 1
    assert result["conflicts"][0]["value_ids"] == ["x"]
    assert len(result["conflicts"][0]["alternatives"]) == 2

def test_saved_configuration_set_preserves_exact_excel_clipboard_text_through_snapshot_round_trip():
    from models.snapshot import Snapshot
    from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict

    snap = Snapshot()
    entry = add_configuration_set(snap, "ABC", "Standard", LONG)

    assert entry["excel_text"] == LONG

    restored = snapshot_from_dict(snapshot_to_dict(snap))
    saved = get_configuration_set(restored, entry["id"])
    assert saved is not None
    assert saved["base_article"] == "ABC"
    assert saved["name"] == "Standard"
    assert saved["excel_text"] == LONG
    assert saved["grid"] == entry["grid"]




def test_overwrite_configuration_set_replaces_source_and_resets_analysis_but_keeps_identity():
    from services.import_compare.configuration_sets import overwrite_configuration_set

    snap = SimpleNamespace(import_compare_configuration_sets=[])
    entry = add_configuration_set(snap, "ABC", "Standard", LONG)
    entry["analysis_status"] = "Analysed"
    entry["dependencies"] = [{"dependent_id": "old"}]
    entry["review"] = [{"kind": "old"}]
    entry["manual_mappings"] = {"properties": {"1": "p1"}}
    original_id = entry["id"]
    original_created = entry["created_at"]
    replacement = LONG.replace("Fixed", "Height adjustable")

    updated = overwrite_configuration_set(
        snap, original_id, "ABC", "Standard", replacement)

    assert updated["id"] == original_id
    assert updated["created_at"] == original_created
    assert updated["excel_text"] == replacement
    assert updated["analysis_status"] == "Not analysed"
    assert updated["dependencies"] == []
    assert updated["review"] == []
    assert "manual_mappings" not in updated
    assert len(list_configuration_sets(snap, "ABC")) == 1


def test_overwrite_configuration_set_rejects_duplicate_name_on_another_set():
    from services.import_compare.configuration_sets import overwrite_configuration_set

    snap = SimpleNamespace(import_compare_configuration_sets=[])
    first = add_configuration_set(snap, "ABC", "Standard", LONG)
    add_configuration_set(snap, "ABC", "Alternative", LONG)
    with pytest.raises(ValueError, match="already exists"):
        overwrite_configuration_set(snap, first["id"], "ABC", "Alternative", LONG)
