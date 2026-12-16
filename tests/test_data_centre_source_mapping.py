import pytest

from data_centre.storage.database import DataCentreDatabase
from data_centre.domains.raw_inventory import RawOptionValueInventoryRepository, RawOptionValueRecord
from data_centre.domains.standardisation import StandardisationRepository


def _record(key, value):
    return RawOptionValueRecord(
        source_key=key, source_system="OCD", manufacturer="MK", program="Seating",
        series_id="SER-1", series_name="Series One", article_nr="A-100",
        property_class_id="Option", property_id="finish", property_text_id="t1",
        property_name="Finish", option_id="finish", option_text_id="t2",
        option_name="Finish", option_value_id=key, option_value_text_id="t3",
        option_value=value,
    )


def _repos(tmp_path):
    db = DataCentreDatabase(tmp_path / "mapping.sqlite3")
    raw = RawOptionValueInventoryRepository(db)
    standards = StandardisationRepository(db)
    raw.upsert_many([_record("raw-1", "Black"), _record("raw-2", "Black")])
    return standards


def test_explicit_source_mapping_and_unmapping_keep_history(tmp_path):
    repo = _repos(tmp_path)
    standard_id = repo.create_draft(category="option_value", standard_text="Black")
    repo.approve(standard_id)
    result = repo.map_source_keys(
        category="option_value", source_keys=["raw-1", "raw-2"], standard_id=standard_id
    )
    assert result["mapped"] == 2
    assert repo.statistics()["mapped_occurrences"] == 2
    assert len(repo.mapping_history(source_key="raw-1")) == 1

    removed = repo.unmap_source_keys(category="option_value", source_keys=["raw-1"])
    assert removed["unmapped"] == 1
    history = repo.mapping_history(source_key="raw-1")
    assert [event["action"] for event in history] == ["unmapped", "mapped"]
    assert repo.statistics()["mapped_occurrences"] == 1


def test_explicit_mapping_rejects_draft_wrong_category_missing_and_conflicting_keys(tmp_path):
    repo = _repos(tmp_path)
    draft = repo.create_draft(category="option_value", standard_text="Black")
    with pytest.raises(ValueError, match="Only approved"):
        repo.map_source_keys(category="option_value", source_keys=["raw-1"], standard_id=draft)

    approved = repo.create_draft(category="option_name", standard_text="Finish")
    repo.approve(approved)
    with pytest.raises(ValueError, match="does not match"):
        repo.map_source_keys(category="option_value", source_keys=["raw-1"], standard_id=approved)

    black = repo.create_draft(category="option_value", standard_text="Black")
    repo.approve(black)
    with pytest.raises(ValueError, match="no longer exist"):
        repo.map_source_keys(category="option_value", source_keys=["missing"], standard_id=black)
    repo.map_source_keys(category="option_value", source_keys=["raw-1"], standard_id=black)

    other = repo.create_draft(category="option_value", standard_text="Dark Black")
    repo.approve(other)
    with pytest.raises(ValueError, match="already mapped"):
        repo.map_source_keys(category="option_value", source_keys=["raw-1", "raw-2"], standard_id=other)
    assert repo.statistics()["mapped_occurrences"] == 1

def test_one_raw_occurrence_can_be_mapped_independently_in_all_three_categories(tmp_path):
    repo = _repos(tmp_path)
    raw_key = "raw-1"
    for category, text in (
        ("property_name", "Finish"),
        ("option_name", "Finish"),
        ("option_value", "Black"),
    ):
        standard_id = repo.create_draft(category=category, standard_text=text)
        repo.approve(standard_id)
        result = repo.map_source_keys(
            category=category, source_keys=[raw_key], standard_id=standard_id
        )
        assert result["mapped"] == 1
    assert repo.statistics()["mapped_occurrences"] == 3
    assert len(repo.mapping_history(source_key=raw_key)) == 3
    assert len(repo.list_mappings(category="property_name")["rows"]) == 1
    assert len(repo.list_mappings(category="option_name")["rows"]) == 1
    assert len(repo.list_mappings(category="option_value")["rows"]) == 1
