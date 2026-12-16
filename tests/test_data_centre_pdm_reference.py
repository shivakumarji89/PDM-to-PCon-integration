import pytest

from data_centre.storage.database import DataCentreDatabase, SCHEMA_VERSION
from data_centre.domains.pdm_reference import PdmReferenceRecord, PdmReferenceRepository
from data_centre.domains.standardisation import StandardisationRepository


def _repositories(tmp_path):
    database = DataCentreDatabase(tmp_path / "data-centre.sqlite3")
    return database, PdmReferenceRepository(database), StandardisationRepository(database)


def _record(text="Matte Black", article="A-100"):
    return PdmReferenceRecord(
        manufacturer="MK", program="Seating", series_id="SER-1",
        series_name="Series One", article_nr=article, category="option_value",
        source_text=text, source_entity_type="option_value",
        source_entity_id=f"finish:{article}", source_field="value",
        source_context={"property": "Finish"},
    )


def test_pdm_reference_schema_is_migrated_and_kept_separate(tmp_path):
    database, pdm, standards = _repositories(tmp_path)
    assert SCHEMA_VERSION == 10
    with database.read_connection() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 10

    standard_id = standards.create_draft(
        category="option_value", standard_text="Matte Black"
    )
    result = pdm.upsert_many([_record()])
    assert result == {"inserted": 1, "updated": 0, "total_processed": 1}
    assert pdm.list_page()["total"] == 1
    assert standards.get(standard_id)["status"] == "draft"
    assert standards.statistics()["mapped_occurrences"] == 0


def test_pdm_reference_upsert_is_idempotent_and_preserves_identity(tmp_path):
    _, pdm, _ = _repositories(tmp_path)
    record = _record()
    assert pdm.upsert_many([record])["inserted"] == 1
    assert pdm.upsert_many([record])["updated"] == 1
    assert pdm.list_page()["total"] == 1


def test_incomplete_scan_cannot_mark_pdm_references_absent(tmp_path):
    _, pdm, _ = _repositories(tmp_path)
    record = _record()
    pdm.upsert_many([record])
    with pytest.raises(ValueError, match="incomplete scan"):
        pdm.mark_scope_absent(
            manufacturer="MK", program="Seating", series_id="SER-1",
            seen_keys=set(), scan_complete=False,
        )
    assert pdm.list_page()["total"] == 1


def test_complete_scan_marks_only_missing_scope_records_inactive(tmp_path):
    _, pdm, _ = _repositories(tmp_path)
    first, second = _record(article="A-100"), _record(article="A-200")
    pdm.upsert_many([first, second])
    removed = pdm.mark_scope_absent(
        manufacturer="MK", program="Seating", series_id="SER-1",
        seen_keys={first.reference_key}, scan_complete=True,
    )
    assert removed == 1
    assert pdm.list_page()["total"] == 1
    assert pdm.list_page(active_only=False)["total"] == 2


def test_pdm_comparison_is_read_only_and_only_matches_same_category(tmp_path):
    _, pdm, standards = _repositories(tmp_path)
    standard_id = standards.create_draft(
        category="option_value", standard_text="Matte Black"
    )
    pdm.upsert_many([_record(), _record(text="Matte Black", article="A-200")])
    rows = pdm.compare_to_internal_standards()["rows"]
    assert len(rows) == 2
    assert all(row["standard_id"] == standard_id for row in rows)
    assert all(row["comparison_status"] == "exact_non_approved_match" for row in rows)
    assert standards.statistics()["mapped_occurrences"] == 0

from types import SimpleNamespace

from data_centre.domains.pdm_reference import (
    PdmReferenceExtractionService, records_from_pdm_snapshots,
)


def test_snapshot_adapter_extracts_only_supported_english_text_blocks():
    product = SimpleNamespace(
        id="P-1", code="SER-1", series_id="SER-1", range_name="Series One",
        manufacturer="MK",
    )
    snapshot = SimpleNamespace(
        id="snapshot-1", product=product,
        metadata=SimpleNamespace(product_code="SER-1"),
        text_blocks=[
            SimpleNamespace(name="Finish", type_code="option", en="Finish"),
            SimpleNamespace(name="Finish_Black", type_code="optionvalue", en="Black"),
            SimpleNamespace(name="SeatWidth", type_code="property", en="Seat Width"),
            SimpleNamespace(name="Article", type_code="artshort", en="Chair"),
            SimpleNamespace(name="Empty", type_code="option", en=" "),
        ],
    )
    records = records_from_pdm_snapshots([snapshot])
    assert [(row.category, row.source_text) for row in records] == [
        ("option_name", "Finish"),
        ("option_value", "Black"),
        ("property_name", "Seat Width"),
    ]
    assert all(row.series_id == "SER-1" for row in records)


def test_extraction_service_does_not_persist_partial_pdm_scan(tmp_path):
    database = DataCentreDatabase(tmp_path / "partial.sqlite3")
    group = SimpleNamespace(
        series_id="SER-1", series_name="Series One", manufacturer="MK",
        program="Seating", products=(),
    )

    class PartialLoader:
        def load_snapshots(self, groups, **kwargs):
            return SimpleNamespace(
                snapshots=(), issues=(SimpleNamespace(message="load failed"),),
                cancelled=False,
            )

    result = PdmReferenceExtractionService(database, PartialLoader()).extract([group])
    assert result["status"] == "failed"
    assert result["persisted"] == 0
    assert PdmReferenceRepository(database).list_page()["total"] == 0

def test_successful_pdm_extraction_writes_separate_reference_layer(tmp_path):
    database = DataCentreDatabase(tmp_path / "successful.sqlite3")
    product = SimpleNamespace(
        id="P-1", code="SER-1", series_id="SER-1", range_name="Series One",
        manufacturer="MK",
    )
    snapshot = SimpleNamespace(
        id="snapshot-1", product=product,
        metadata=SimpleNamespace(product_code="SER-1"),
        text_blocks=[SimpleNamespace(name="Finish", type_code="option", en="Finish")],
    )
    group = SimpleNamespace(series_id="SER-1", series_name="Series One", products=())

    class CompleteLoader:
        def load_snapshots(self, groups, **kwargs):
            return SimpleNamespace(snapshots=(snapshot,), issues=(), cancelled=False)

    result = PdmReferenceExtractionService(database, CompleteLoader()).extract([group])
    assert result["status"] == "completed"
    assert result["inserted"] == 1
    assert PdmReferenceRepository(database).list_page()["total"] == 1
