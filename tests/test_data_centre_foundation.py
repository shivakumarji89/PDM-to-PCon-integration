"""Isolated tests for the Data Centre SQLite foundation and Text Master domain."""
import json
import sqlite3
import pytest
from openpyxl import Workbook
from data_centre.domains.text_master import ConcurrencyError, DuplicateTextError, InvalidTextEntryError, TextCategory, TextMasterService, TextMasterStatus
from data_centre.storage.database import DataCentreDatabase, SCHEMA_VERSION, UnsupportedSchemaVersionError, _MIGRATIONS
from data_centre.domains.text_master import TextMasterScanService, TextSourceRecord
from data_centre.domains.text_master.pdm_series_loader import PdmSeriesGroup, PdmSeriesTextSourceLoader
from models.snapshot import Snapshot, SnapshotMetadata
from models.product import Product
from models.text_block import TextBlock

@pytest.fixture
def service(tmp_path):
    return TextMasterService(DataCentreDatabase(tmp_path / "data-centre" / "master.sqlite3"))

def test_store_is_created_and_migrated(service):
    assert service.database.path.is_file()
    with service.database.read_connection() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "text_master_entries", "text_source_occurrences", "audit_events",
        "refresh_runs", "text_scan_staging", "ocd_classification_overrides", "text_source_observations",
    } <= tables

def test_create_draft_assigns_stable_id_and_audit_event(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "  Width  ", actor="tester")
    assert entry.english_text == "Width" and entry.comparison_key == "Width"
    assert entry.status is TextMasterStatus.DRAFT and entry.revision == 1
    assert service.get(entry.master_text_id) == entry
    history = service.audit_history(entry.master_text_id)
    assert len(history) == 1 and history[0]["action"] == "created" and history[0]["actor"] == "tester"

def test_duplicate_is_category_aware_and_only_trims_outer_whitespace(service):
    first = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    with pytest.raises(DuplicateTextError): service.create_draft(TextCategory.PROPERTY_NAME, " Width ")
    second = service.create_draft(TextCategory.OPTION_NAME, "Width")
    third = service.create_draft(TextCategory.PROPERTY_NAME, "width")
    fourth = service.create_draft(TextCategory.PROPERTY_NAME, "Overall Width")
    assert len({first.master_text_id, second.master_text_id, third.master_text_id, fourth.master_text_id}) == 4

def test_blank_and_invalid_categories_are_rejected(service):
    with pytest.raises(InvalidTextEntryError): service.create_draft(TextCategory.PROPERTY_NAME, "  \t ")
    with pytest.raises(InvalidTextEntryError): service.create_draft("translation", "Width")

def test_exact_lookup_returns_only_approved_same_category_entry(service):
    draft = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    assert service.find_approved_exact(TextCategory.PROPERTY_NAME, "Width") is None
    approved = service.approve(draft.master_text_id, 1, actor="reviewer")
    assert approved.status is TextMasterStatus.APPROVED
    assert service.find_approved_exact(TextCategory.PROPERTY_NAME, " Width ").master_text_id == draft.master_text_id
    assert service.find_approved_exact(TextCategory.OPTION_NAME, "Width") is None
    assert service.find_approved_exact(TextCategory.PROPERTY_NAME, "width") is None

def test_update_keeps_id_increments_revision_and_is_audited(service):
    entry = service.create_draft(TextCategory.PROPERTY_VALUE, "Black")
    updated = service.update_english_text(entry.master_text_id, "  Graphite ", 1, actor="editor")
    assert updated.master_text_id == entry.master_text_id and updated.english_text == "Graphite" and updated.revision == 2
    assert [event["action"] for event in service.audit_history(entry.master_text_id)] == ["created", "english_text_updated"]

def test_audit_event_order_is_stable_when_timestamps_are_identical(service, monkeypatch):
    import data_centre.domains.text_master.repository as repository_module

    # Reproduce the timestamp collision that previously let random UUID ordering
    # place an update before the creation event.
    monkeypatch.setattr(
        repository_module,
        "_now",
        lambda: "2026-12-11T00:00:00.000000+00:00",
    )

    entry = service.create_draft(TextCategory.PROPERTY_VALUE, "Black")
    service.update_english_text(entry.master_text_id, "Graphite", entry.revision)

    history = service.audit_history(entry.master_text_id)
    assert [event["action"] for event in history] == [
        "created",
        "english_text_updated",
    ]

    # The global recent-events view is newest-first, including tied timestamps.
    recent = service.recent_audit_events()
    assert [event["action"] for event in recent] == [
        "english_text_updated",
        "created",
    ]


def test_stale_revision_is_rejected(service):
    entry = service.create_draft(TextCategory.OPTION_VALUE, "Fixed")
    service.update_english_text(entry.master_text_id, "Adjustable", 1)
    with pytest.raises(ConcurrencyError): service.update_english_text(entry.master_text_id, "Movable", 1)

def test_archive_is_audited_and_archived_entry_is_not_an_exact_match(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Depth")
    approved = service.approve(entry.master_text_id, 1)
    archived = service.archive(entry.master_text_id, approved.revision)
    assert archived.status is TextMasterStatus.ARCHIVED
    assert service.find_approved_exact(TextCategory.PROPERTY_NAME, "Depth") is None
    assert [event["action"] for event in service.audit_history(entry.master_text_id)] == ["created", "status_changed_to_approved", "status_changed_to_archived"]

def test_unique_constraint_failure_rolls_back_audit_and_entry(service):
    service.create_draft(TextCategory.PROPERTY_NAME, "Height")
    with pytest.raises(DuplicateTextError): service.create_draft(TextCategory.PROPERTY_NAME, "Height")
    entries = service.list_entries()
    assert len(entries) == 1 and len(service.audit_history(entries[0].master_text_id)) == 1

def test_migration_backs_up_existing_database_before_upgrade(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE legacy_data (value TEXT)")
    connection.execute("INSERT INTO legacy_data VALUES ('keep')")
    connection.commit(); connection.close()
    DataCentreDatabase(path).initialize()
    backups = list(tmp_path.glob("legacy.sqlite3.pre-migration-*.bak"))
    assert len(backups) == 1
    backup = sqlite3.connect(backups[0])
    try:
        assert backup.execute("SELECT value FROM legacy_data").fetchone()[0] == "keep"
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 0
    finally: backup.close()

def test_newer_schema_is_not_modified(tmp_path):
    path = tmp_path / "future.sqlite3"
    connection = sqlite3.connect(path); connection.execute("PRAGMA user_version = 999"); connection.close()
    with pytest.raises(UnsupportedSchemaVersionError): DataCentreDatabase(path).initialize()
    check = sqlite3.connect(path)
    try: assert check.execute("PRAGMA user_version").fetchone()[0] == 999
    finally: check.close()

def test_list_filters_category_status_and_text(service):
    a = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    b = service.create_draft(TextCategory.OPTION_NAME, "Width Option")
    service.approve(a.master_text_id, 1)
    assert [x.master_text_id for x in service.list_entries(category=TextCategory.PROPERTY_NAME)] == [a.master_text_id]
    assert [x.master_text_id for x in service.list_entries(status=TextMasterStatus.APPROVED)] == [a.master_text_id]
    assert [x.master_text_id for x in service.list_entries(search="Option")] == [b.master_text_id]


def test_editing_approved_english_returns_entry_to_draft_for_reapproval(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    approved = service.approve(entry.master_text_id, 1)
    updated = service.update_english_text(entry.master_text_id, "Surface Finish", approved.revision)
    assert updated.status is TextMasterStatus.DRAFT
    assert updated.revision == 3
    assert service.find_approved_exact(TextCategory.PROPERTY_NAME, "Surface Finish") is None


def test_statistics_are_derived_from_stored_entries(service):
    draft = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    approved = service.create_draft(TextCategory.OPTION_NAME, "Castor")
    service.approve(approved.master_text_id, 1)
    stats = service.statistics()
    assert stats["total"] == 2
    assert stats["draft"] == 1 and stats["approved"] == 1 and stats["archived"] == 0
    assert stats["categories"] == {"property_name": 1, "option_name": 1}
    assert stats["occurrences"] == 0


def test_excel_export_and_import_preserve_stable_ids(tmp_path, service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    path = tmp_path / "text-master.xlsx"
    service.export_excel(path)
    preview = service.preview_excel_import(path)
    assert preview.can_commit
    assert preview.unchanged_count == 1
    result = service.commit_excel_import(preview)
    assert result == {"created": 0, "updated": 0, "unchanged": 1, "backup_path": None}
    assert service.get(entry.master_text_id).master_text_id == entry.master_text_id


def test_excel_import_creates_new_drafts_and_audits_them(tmp_path, service):
    from openpyxl import Workbook
    path = tmp_path / "new-entries.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Text Master"
    sheet.append(["Master Text ID", "Category", "English Text", "Status", "Revision"])
    sheet.append(["", "Property Name", "Depth", "approved", 1])
    workbook.save(path)
    preview = service.preview_excel_import(path)
    assert preview.can_commit and preview.new_count == 1
    result = service.commit_excel_import(preview)
    assert result["created"] == 1
    assert result["backup_path"]
    backup = sqlite3.connect(result["backup_path"])
    try:
        assert backup.execute("SELECT COUNT(*) FROM text_master_entries").fetchone()[0] == 0
    finally:
        backup.close()
    entry = service.find_approved_exact(TextCategory.PROPERTY_NAME, "Depth")
    assert entry is None
    created = service.list_entries(search="Depth")[0]
    assert created.status is TextMasterStatus.DRAFT
    assert service.audit_history(created.master_text_id)[0]["action"] == "created_by_excel_import"


def test_excel_import_rejects_duplicate_category_text_without_partial_commit(tmp_path, service):
    from openpyxl import Workbook
    path = tmp_path / "duplicates.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Master Text ID", "Category", "English Text"])
    sheet.append(["", "Property Name", "Height"])
    sheet.append(["", "Property Name", "Height"])
    workbook.save(path)
    preview = service.preview_excel_import(path)
    assert not preview.can_commit and preview.issues
    with pytest.raises(ValueError):
        service.commit_excel_import(preview)
    assert service.list_entries() == []


def test_excel_import_update_to_approved_entry_requires_reapproval(tmp_path, service):
    from openpyxl import Workbook
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    approved = service.approve(entry.master_text_id, 1)
    path = tmp_path / "approved-edit.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Text Master"
    sheet.append(["Master Text ID", "Category", "English Text", "Status", "Revision"])
    sheet.append([entry.master_text_id, "property_name", "Surface Finish", "approved", approved.revision])
    workbook.save(path)
    preview = service.preview_excel_import(path)
    assert preview.can_commit and preview.update_count == 1
    service.commit_excel_import(preview)
    updated = service.get(entry.master_text_id)
    assert updated.english_text == "Surface Finish"
    assert updated.status is TextMasterStatus.DRAFT
    assert updated.revision == approved.revision + 1


def test_excel_import_flags_update_that_duplicates_another_master_entry(tmp_path, service):
    first = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.create_draft(TextCategory.PROPERTY_NAME, "Depth")
    path = tmp_path / "conflicting-update.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Master Text ID", "Category", "English Text"])
    sheet.append([first.master_text_id, "property_name", "Depth"])
    workbook.save(path)
    preview = service.preview_excel_import(path)
    assert not preview.can_commit
    assert any("another Master Text ID" in issue.message for issue in preview.issues)


def _source_record(text, entity_id, *, category=TextCategory.PROPERTY_NAME, series_id="SERIES-1"):
    return TextSourceRecord(
        category=category, source_text=text, source_system="PDM", series_id=series_id,
        source_entity_type="property", source_entity_id=entity_id,
        source_field=category.value, manufacturer="HM", series_name="Test Series",
    )


def test_scan_classifies_exact_suggestion_and_new_candidate_without_source_writes(service):
    finish = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    service.approve(finish.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    result = scanner.scan([
        _source_record("Finish", "P-1"),
        _source_record("Finishes", "P-2"),
        _source_record("Unique Surface Treatment", "P-3"),
    ], scope={"manufacturer": "HM"})
    assert result.scanned_count == 3
    assert result.exact_match_count == 1
    assert result.standardisation_suggestion_count == 1
    assert result.new_candidate_count == 1
    assert result.conflict_count == 0
    rows = scanner.list_staging(result.refresh_run_id)
    assert {row["classification"] for row in rows} == {
        "exact_match", "possible_standardisation", "new_candidate"
    }
    assert service.statistics()["occurrences"] == 0


def test_scan_exact_matches_can_be_mapped_idempotently(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(entry.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    record = _source_record("Width", "P-10")
    first = scanner.scan([record])
    assert scanner.apply_exact_matches(first.refresh_run_id) == 1
    assert service.statistics()["occurrences"] == 1
    second = scanner.scan([record], mode="incremental")
    assert second.scanned_count == 1
    assert second.staged_count == 0
    assert second.unchanged_source_count == 1
    assert second.exact_match_count == 0
    assert scanner.apply_exact_matches(second.refresh_run_id) == 0
    assert service.statistics()["occurrences"] == 1


def test_standardisation_suggestion_requires_explicit_approval(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    service.approve(entry.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    result = scanner.scan([_source_record("Finishes", "P-20")])
    stage = scanner.list_staging(result.refresh_run_id)[0]
    assert stage["classification"] == "possible_standardisation"
    assert stage["review_status"] == "pending"
    scanner.approve_standardisation(stage["staging_id"], entry.master_text_id)
    updated = scanner.list_staging(result.refresh_run_id)[0]
    assert updated["review_status"] == "mapped"
    assert updated["matched_master_text_id"] == entry.master_text_id
    assert service.statistics()["occurrences"] == 1


def test_new_scan_candidate_creates_draft_not_approved_entry(service):
    scanner = TextMasterScanService(service.database)
    result = scanner.scan([_source_record("Distinct New Terminology", "P-30")])
    stage = scanner.list_staging(result.refresh_run_id)[0]
    master_id = scanner.create_draft_from_candidate(stage["staging_id"])
    entry = service.get(master_id)
    assert entry.status is TextMasterStatus.DRAFT
    assert entry.english_text == "Distinct New Terminology"
    assert scanner.list_staging(result.refresh_run_id)[0]["review_status"] == "draft_created"
    assert service.statistics()["occurrences"] == 1


def test_existing_source_mapping_with_changed_master_target_is_a_conflict(service):
    finish = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    service.approve(finish.master_text_id, 1)
    finishes = service.create_draft(TextCategory.PROPERTY_NAME, "Finishes")
    service.approve(finishes.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    original = _source_record("Finish", "P-40")
    first = scanner.scan([original])
    scanner.apply_exact_matches(first.refresh_run_id)
    changed = scanner.scan([_source_record("Finishes", "P-40")])
    assert changed.conflict_count == 1
    conflict = scanner.list_staging(changed.refresh_run_id)[0]
    assert conflict["classification"] == "conflict"
    scanner.resolve_conflict(conflict["staging_id"], finishes.master_text_id)
    resolved = scanner.list_staging(changed.refresh_run_id)[0]
    assert resolved["review_status"] == "mapped"
    with service.database.read_connection() as connection:
        mapped = connection.execute(
            "SELECT master_text_id FROM text_source_occurrences WHERE source_entity_id = 'P-40'"
        ).fetchone()
    assert mapped["master_text_id"] == finishes.master_text_id


def test_duplicate_source_occurrence_in_same_scan_is_reported_and_ignored(service):
    scanner = TextMasterScanService(service.database)
    record = _source_record("New Text", "P-50")
    result = scanner.scan([record, record])
    assert result.scanned_count == 1
    assert len(result.input_issues) == 1
    assert "Duplicate source occurrence" in result.input_issues[0].message


def test_schema_v1_migrates_to_v3_with_backup(tmp_path):
    path = tmp_path / "v1.sqlite3"
    connection = sqlite3.connect(path)
    for statement in _MIGRATIONS[1]:
        connection.execute(statement)
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()
    database = DataCentreDatabase(path)
    database.initialize()
    with database.read_connection() as migrated:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='text_scan_staging'"
        ).fetchone() is not None
    assert len(list(tmp_path.glob("v1.sqlite3.pre-migration-*.bak"))) == 1


def test_snapshot_adapter_extracts_only_four_english_text_categories(service):
    snapshot = Snapshot(
        id="SNAP-1",
        metadata=SnapshotMetadata(source="PDM", product_code="PRD-01"),
        product=Product(code="PRD-01", name="Example Chair", series_id="SER-01", range_name="Example Range"),
        text_blocks=[
            TextBlock(name="PROP.WIDTH", type_code="property", en="Width"),
            TextBlock(name="PROPVAL.BLACK", type_code="propvalue", en="Black"),
            TextBlock(name="OPTION.CASTOR", type_code="option", en="Castor"),
            TextBlock(name="OPTIONVALUE.GLIDE", type_code="optionvalue", en="Glides"),
            TextBlock(name="ARTICLE.LONG", type_code="artlong", en="Long description"),
        ],
    )
    scanner = TextMasterScanService(service.database)
    result = scanner.scan_snapshot(snapshot)
    rows = scanner.list_staging(result.refresh_run_id)
    assert result.scanned_count == 4
    assert {row["category"] for row in rows} == {
        "property_name", "property_value", "option_name", "option_value"
    }
    assert {row["source_text"] for row in rows} == {"Width", "Black", "Castor", "Glides"}
    assert all(row["series_id"] == "SER-01" for row in rows)
    assert snapshot.text_blocks[-1].en == "Long description"


def test_full_and_incremental_scans_preserve_approved_standardisation_mapping(service):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    service.approve(master.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    record = _source_record("Finishes", "P-60")
    first = scanner.scan([record])
    stage = scanner.list_staging(first.refresh_run_id)[0]
    scanner.approve_standardisation(stage["staging_id"], master.master_text_id)

    full = scanner.scan([record], mode="full")
    full_stage = scanner.list_staging(full.refresh_run_id)[0]
    assert full_stage["classification"] == "possible_standardisation"
    assert full_stage["review_status"] == "mapped"
    assert full_stage["matched_master_text_id"] == master.master_text_id

    incremental = scanner.scan([record], mode="incremental")
    assert incremental.scanned_count == 1
    assert incremental.staged_count == 0
    assert incremental.unchanged_source_count == 1


def _series_snapshot(series_id, text="Width"):
    product_code = f"PRD-{series_id}"
    return Snapshot(
        id=f"SNAP-{series_id}",
        metadata=SnapshotMetadata(source="PDM", product_code=product_code),
        product=Product(
            code=product_code, name=f"Product {series_id}",
            series_id=series_id, range_name=f"Range {series_id}",
        ),
        text_blocks=[TextBlock(name="PROP.WIDTH", type_code="property", en=text)],
    )


def test_multi_series_scan_uses_one_shared_master_and_preserves_series_provenance(service):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    scanner = TextMasterScanService(service.database)

    result = scanner.scan_snapshots([
        _series_snapshot("SER-01"),
        _series_snapshot("SER-02"),
    ])

    assert result.scanned_count == 2
    assert result.staged_count == 2
    assert result.exact_match_count == 2
    assert scanner.apply_exact_matches(result.refresh_run_id) == 2
    assert service.statistics()["occurrences"] == 2
    assert len(service.list_entries(category=TextCategory.PROPERTY_NAME)) == 1

    run = next(
        item for item in scanner.list_runs()
        if item["refresh_run_id"] == result.refresh_run_id
    )
    scope = json.loads(run["scope_json"])
    assert scope["series_count"] == 2
    assert {item["series_id"] for item in scope["series"]} == {"SER-01", "SER-02"}

    with service.database.read_connection() as connection:
        series_ids = {
            row["series_id"]
            for row in connection.execute(
                "SELECT series_id FROM text_source_occurrences"
            ).fetchall()
        }
    assert series_ids == {"SER-01", "SER-02"}


def test_multi_series_scan_rejects_duplicate_series_in_same_batch(service):
    scanner = TextMasterScanService(service.database)
    snapshot = _series_snapshot("SER-01")
    with pytest.raises(ValueError, match="Duplicate product series"):
        scanner.scan_snapshots([snapshot, snapshot])
    assert scanner.list_runs() == []



def test_pdm_series_loader_groups_products_by_stable_series_id():
    loader = object.__new__(PdmSeriesTextSourceLoader)
    loader.pdm_service = type("Pdm", (), {
        "get_cached_products": lambda self: [
            Product(id="P-2", code="P2", name="Product 2", series_id="SER-1", range_name="Range One"),
            Product(id="P-1", code="P1", name="Product 1", series_id="SER-1", range_name="Range One"),
            Product(id="P-3", code="P3", name="Product 3", series_id="SER-2", range_name="Range Two"),
            Product(id="P-4", code="P4", name="No Range"),
        ]
    })()

    groups = loader.list_series()

    assert [group.series_id for group in groups] == ["SER-1", "SER-2"]
    assert [product.id for product in groups[0].products] == ["P-2", "P-1"]
    assert groups[0].series_name == "Range One"


def test_pdm_series_loader_reports_partial_failures_and_derives_text_blocks():
    class FakePdm:
        def load_family(self, products, family_name, initialize_engineering):
            if family_name == "Broken Range":
                return type("Result", (), {"ok": False, "snapshot": None, "message": "PDM unavailable"})()
            snapshot = _series_snapshot("SER-OK")
            return type("Result", (), {"ok": True, "snapshot": snapshot, "message": "Loaded"})()

    class FakeTextService:
        def rebuild_text_blocks(self, snapshot):
            snapshot.text_blocks = [TextBlock(name="PROP.WIDTH", type_code="property", en="Width")]
            return snapshot.text_blocks

    loader = object.__new__(PdmSeriesTextSourceLoader)
    loader.pdm_service = FakePdm()
    loader.context = type("Context", (), {"engineering_text_service": FakeTextService()})()
    groups = [
        PdmSeriesGroup("SER-OK", "Working Range", (Product(id="P1", code="P1"),)),
        PdmSeriesGroup("SER-BAD", "Broken Range", (Product(id="P2", code="P2"),)),
    ]

    result = loader.load_snapshots(groups)

    assert len(result.snapshots) == 1
    assert result.snapshots[0].metadata.source == "PDM"
    assert result.snapshots[0].product.series_id == "SER-OK"
    assert len(result.snapshots[0].text_blocks) == 1
    assert len(result.issues) == 1
    assert result.issues[0].series_id == "SER-BAD"
    assert result.issues[0].message == "PDM unavailable"


def test_pdm_series_loader_honours_cancellation_between_series():
    from threading import Event

    class FakePdm:
        calls = 0

        def load_family(self, products, family_name, initialize_engineering):
            self.calls += 1
            event.set()
            return type("Result", (), {
                "ok": True, "snapshot": _series_snapshot("SER-1"), "message": "Loaded"
            })()

    class FakeTextService:
        def rebuild_text_blocks(self, snapshot):
            snapshot.text_blocks = []
            return []

    event = Event()
    loader = object.__new__(PdmSeriesTextSourceLoader)
    loader.pdm_service = FakePdm()
    loader.context = type("Context", (), {"engineering_text_service": FakeTextService()})()
    groups = [
        PdmSeriesGroup("SER-1", "Range One", (Product(id="P1", code="P1"),)),
        PdmSeriesGroup("SER-2", "Range Two", (Product(id="P2", code="P2"),)),
    ]

    result = loader.load_snapshots(groups, cancel_event=event)

    assert result.cancelled is True
    assert len(result.snapshots) == 1
    assert loader.pdm_service.calls == 1


def test_one_draft_decision_maps_identical_candidates_across_selected_series(service):
    scanner = TextMasterScanService(service.database)
    records = [
        _source_record("Unique Shared Label", "P-70", series_id="SER-70"),
        _source_record("Unique Shared Label", "P-70", series_id="SER-71"),
    ]
    result = scanner.scan(records)
    stages = scanner.list_staging(result.refresh_run_id)
    assert len(stages) == 2
    assert all(row["classification"] == "new_candidate" for row in stages)

    master_id = scanner.create_draft_from_candidate(stages[0]["staging_id"])
    mapped = scanner.list_staging(result.refresh_run_id)

    assert all(row["review_status"] == "draft_created" for row in mapped)
    assert {row["matched_master_text_id"] for row in mapped} == {master_id}
    assert service.get(master_id).status is TextMasterStatus.DRAFT
    assert service.statistics()["occurrences"] == 2
    assert service.statistics()["total"] == 1


def test_later_series_reuses_existing_draft_instead_of_creating_duplicate(service):
    scanner = TextMasterScanService(service.database)
    first = scanner.scan([
        _source_record("Shared Draft Term", "P-80", series_id="SER-80"),
    ])
    draft_id = scanner.create_draft_from_candidate(
        scanner.list_staging(first.refresh_run_id)[0]["staging_id"]
    )

    later = scanner.scan([
        _source_record("Shared Draft Term", "P-81", series_id="SER-81"),
    ])
    later_stage = scanner.list_staging(later.refresh_run_id)[0]
    assert later_stage["classification"] == "new_candidate"
    assert later_stage["matched_master_text_id"] == draft_id
    assert later_stage["review_status"] == "pending"

    reused_id = scanner.create_draft_from_candidate(later_stage["staging_id"])
    assert reused_id == draft_id
    assert service.statistics()["total"] == 1
    assert service.statistics()["occurrences"] == 2


def test_incremental_scan_skips_unchanged_draft_mapped_occurrence(service):
    scanner = TextMasterScanService(service.database)
    first = scanner.scan([
        _source_record("Draft Mapping", "P-90", series_id="SER-90"),
    ])
    scanner.create_draft_from_candidate(scanner.list_staging(first.refresh_run_id)[0]["staging_id"])

    incremental = scanner.scan([
        _source_record("Draft Mapping", "P-90", series_id="SER-90"),
    ], mode="incremental")

    assert incremental.scanned_count == 1
    assert incremental.staged_count == 0
    assert incremental.unchanged_source_count == 1


def test_one_standardisation_decision_maps_identical_source_text_across_series(service):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Finish")
    service.approve(master.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    result = scanner.scan([
        _source_record("Finishes", "PROP.FINISH", series_id="SER-100"),
        _source_record("Finishes", "PROP.FINISH", series_id="SER-101"),
    ])
    stages = scanner.list_staging(result.refresh_run_id)
    assert len(stages) == 2
    assert all(row["classification"] == "possible_standardisation" for row in stages)

    scanner.approve_standardisation(stages[0]["staging_id"], master.master_text_id)
    mapped = scanner.list_staging(result.refresh_run_id)

    assert all(row["review_status"] == "mapped" for row in mapped)
    assert {row["matched_master_text_id"] for row in mapped} == {master.master_text_id}
    assert service.statistics()["occurrences"] == 2

def test_incremental_scan_normalizes_padded_source_identity_before_lookup(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(entry.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    padded = TextSourceRecord(
        category=TextCategory.PROPERTY_NAME,
        source_text="Width",
        source_system=" PDM ",
        series_id=" SER-PADDED ",
        source_entity_type=" property ",
        source_entity_id=" PROP.WIDTH ",
        source_field=" en ",
    )

    first = scanner.scan([padded], mode="full")
    assert scanner.apply_exact_matches(first.refresh_run_id) == 1

    incremental = scanner.scan([padded], mode="incremental")

    assert incremental.scanned_count == 1
    assert incremental.staged_count == 0
    assert incremental.unchanged_source_count == 1

def test_incremental_scan_flags_a_draft_mapping_after_its_english_text_changes(service):
    scanner = TextMasterScanService(service.database)
    first = scanner.scan([
        _source_record("Original candidate", "P-110", series_id="SER-110"),
    ])
    draft_id = scanner.create_draft_from_candidate(
        scanner.list_staging(first.refresh_run_id)[0]["staging_id"]
    )
    draft = service.get(draft_id)
    service.update_english_text(draft_id, "Edited canonical wording", draft.revision)

    incremental = scanner.scan([
        _source_record("Original candidate", "P-110", series_id="SER-110"),
    ], mode="incremental")
    staged = scanner.list_staging(incremental.refresh_run_id)

    assert incremental.staged_count == 1
    assert incremental.unchanged_source_count == 0
    assert staged[0]["classification"] == "conflict"
    assert staged[0]["review_status"] == "pending"

    replacement_draft_id = scanner.create_draft_from_candidate(staged[0]["staging_id"])
    assert replacement_draft_id != draft_id
    assert service.get(replacement_draft_id).english_text == "Original candidate"
    with service.database.read_connection() as connection:
        occurrence = connection.execute(
            "SELECT master_text_id FROM text_source_occurrences WHERE series_id = ?",
            ("SER-110",),
        ).fetchone()
    assert occurrence["master_text_id"] == replacement_draft_id

def test_incremental_last_seen_update_rolls_back_when_refresh_run_cannot_be_saved(service, monkeypatch):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    record = _source_record("Width", "P-120", series_id="SER-120")
    first = scanner.scan([record])
    scanner.apply_exact_matches(first.refresh_run_id)

    with service.database.read_connection() as connection:
        before = connection.execute(
            "SELECT last_seen_at FROM text_source_occurrences WHERE series_id = ?",
            ("SER-120",),
        ).fetchone()["last_seen_at"]

    def fail_save(*args, **kwargs):
        raise RuntimeError("simulated refresh-run persistence failure")

    monkeypatch.setattr(scanner.staging, "save_scan", fail_save)
    with pytest.raises(RuntimeError, match="simulated refresh-run persistence failure"):
        scanner.scan([record], mode="incremental")

    with service.database.read_connection() as connection:
        after = connection.execute(
            "SELECT last_seen_at FROM text_source_occurrences WHERE series_id = ?",
            ("SER-120",),
        ).fetchone()["last_seen_at"]
    assert after == before

def test_pdm_series_loader_can_force_refresh_the_catalogue_cache():
    class FakePdm:
        def __init__(self):
            self.force_refresh_values = []

        def get_cached_products(self, force_refresh=False):
            self.force_refresh_values.append(force_refresh)
            return [
                Product(
                    id="P-REFRESH", code="PR", name="Refresh Product",
                    series_id="SER-REFRESH", range_name="Refresh Range",
                )
            ]

    loader = object.__new__(PdmSeriesTextSourceLoader)
    loader.pdm_service = FakePdm()

    groups = loader.list_series(force_refresh=True)

    assert loader.pdm_service.force_refresh_values == [True]
    assert len(groups) == 1
    assert groups[0].series_id == "SER-REFRESH"

def test_bulk_exact_match_application_does_not_silently_resolve_conflicts(service):
    standard = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(standard.master_text_id, 1)
    scanner = TextMasterScanService(service.database)

    original = scanner.scan([
        _source_record("Widths", "P-130", series_id="SER-130"),
    ])
    original_stage = scanner.list_staging(original.refresh_run_id)[0]
    scanner.approve_standardisation(original_stage["staging_id"], standard.master_text_id)

    exact = service.create_draft(TextCategory.PROPERTY_NAME, "Widths")
    service.approve(exact.master_text_id, 1)

    refreshed = scanner.scan([
        _source_record("Widths", "P-130", series_id="SER-130"),
        _source_record("Widths", "P-131", series_id="SER-131"),
    ])
    before = scanner.list_staging(refreshed.refresh_run_id)
    assert sorted(row["classification"] for row in before) == ["conflict", "exact_match"]

    assert scanner.apply_exact_matches(refreshed.refresh_run_id) == 1

    after = scanner.list_staging(refreshed.refresh_run_id)
    conflict = next(row for row in after if row["classification"] == "conflict")
    exact_match = next(row for row in after if row["classification"] == "exact_match")
    assert conflict["review_status"] == "pending"
    assert exact_match["review_status"] == "mapped"

def test_bulk_exact_match_application_is_atomic_if_a_target_loses_approval(service):
    width = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    depth = service.create_draft(TextCategory.PROPERTY_NAME, "Depth")
    service.approve(width.master_text_id, 1)
    approved_depth = service.approve(depth.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    result = scanner.scan([
        _source_record("Width", "P-140", series_id="SER-140"),
        _source_record("Depth", "P-141", series_id="SER-141"),
    ])

    service.archive(depth.master_text_id, approved_depth.revision)
    with pytest.raises(ValueError, match="no longer approved"):
        scanner.apply_exact_matches(result.refresh_run_id)

    assert service.statistics()["occurrences"] == 0
    assert all(
        row["review_status"] == "pending"
        for row in scanner.list_staging(result.refresh_run_id)
    )

def test_recent_audit_events_include_before_and_after_snapshots(service):
    entry = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.update_english_text(entry.master_text_id, "Overall Width", entry.revision)

    event = next(
        item for item in service.recent_audit_events()
        if item["action"] == "english_text_updated"
    )

    assert json.loads(event["before_json"])["english_text"] == "Width"
    assert json.loads(event["after_json"])["english_text"] == "Overall Width"


def test_incremental_refresh_marks_missing_source_occurrences_inactive_and_reactivates(service):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    record = _source_record("Width", "P-REMOVED", series_id="SER-REMOVED")
    scope = {"source_system": "PDM", "series": [{"series_id": "SER-REMOVED"}]}

    first = scanner.scan([record], scope=scope)
    scanner.apply_exact_matches(first.refresh_run_id)
    removed = scanner.scan([], mode="incremental", scope=scope)

    assert removed.removed_source_count == 1
    assert service.statistics()["occurrences"] == 0
    with service.database.read_connection() as connection:
        inactive = connection.execute(
            "SELECT is_active FROM text_source_occurrences WHERE series_id = ?",
            ("SER-REMOVED",),
        ).fetchone()
    assert inactive["is_active"] == 0

    restored = scanner.scan([record], mode="incremental", scope=scope)
    assert restored.unchanged_source_count == 1
    assert restored.removed_source_count == 0
    assert service.statistics()["occurrences"] == 1


def test_incremental_refresh_updates_changed_article_property_lineage(service):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    scanner = TextMasterScanService(service.database)
    scope = {"source_system": "OCD", "series": [{"series_id": "HM:Program:Series"}]}
    first_record = TextSourceRecord(
        category=TextCategory.PROPERTY_NAME, source_text="Width", source_system="OCD",
        series_id="HM:Program:Series", source_entity_type="ocd_propertytext",
        source_entity_id="T1", source_field="en", manufacturer="HM",
        series_name="Series", source_context={"references": [{"article_nr": "A1", "prop_class": "C1", "property_id": "P1"}]},
    )
    first = scanner.scan([first_record], scope=scope)
    scanner.apply_exact_matches(first.refresh_run_id)

    changed_record = TextSourceRecord(
        category=TextCategory.PROPERTY_NAME, source_text="Width", source_system="OCD",
        series_id="HM:Program:Series", source_entity_type="ocd_propertytext",
        source_entity_id="T1", source_field="en", manufacturer="HM",
        series_name="Series", source_context={"references": [{"article_nr": "A2", "prop_class": "C1", "property_id": "P1"}]},
    )
    changed = scanner.scan([changed_record], mode="incremental", scope=scope)
    stage = scanner.list_staging(changed.refresh_run_id)[0]
    assert stage["classification"] == "exact_match"
    assert stage["review_status"] == "pending"
    scanner.apply_exact_matches(changed.refresh_run_id)

    with service.database.read_connection() as connection:
        occurrence = connection.execute(
            "SELECT source_context_json FROM text_source_occurrences WHERE source_entity_id = 'T1'"
        ).fetchone()
    assert json.loads(occurrence["source_context_json"])["references"][0]["article_nr"] == "A2"


def test_ocd_classification_overrides_are_scoped_and_audited(service):
    from data_centre.domains.text_master.ocd_classification import OcdClassificationRepository

    repository = OcdClassificationRepository(service.database)
    saved = repository.save_override(
        "HM", "Program-A", "CUSTOM_FINISH", "Option",
        reason="Confirmed as selectable finish", actor="reviewer",
    )

    assert saved["category"] == "Option"
    assert repository.list_overrides()[("HM", "Program-A", "CUSTOM_FINISH")] == "Option"
    with service.database.read_connection() as connection:
        event = connection.execute(
            "SELECT action, actor FROM audit_events WHERE entity_type = 'ocd_classification_override'"
        ).fetchone()
    assert event["action"] == "ocd_classification_override_created"
    assert event["actor"] == "reviewer"


def test_schema_v2_migrates_to_v3_with_traceability_and_class_review_tables(tmp_path):
    path = tmp_path / "v2.sqlite3"
    connection = sqlite3.connect(path)
    for version in (1, 2):
        for statement in _MIGRATIONS[version]:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {version}")
    connection.commit()
    connection.close()

    database = DataCentreDatabase(path)
    database.initialize()
    with database.read_connection() as migrated:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        occurrence_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(text_source_occurrences)")}
        staging_columns = {row["name"] for row in migrated.execute("PRAGMA table_info(text_scan_staging)")}
        assert {"is_active", "source_context_json"} <= occurrence_columns
        assert "source_context_json" in staging_columns
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ocd_classification_overrides'"
        ).fetchone() is not None


def test_refresh_staging_supports_pagination_and_comparison_progress(service):
    scanner = TextMasterScanService(service.database)
    progress = []
    records = [
        _source_record("Unique text {}".format(index), "P-PAGE-{}".format(index), series_id="SER-PAGE")
        for index in range(5)
    ]

    result = scanner.scan(records, progress=lambda stage, current, total: progress.append((stage, current, total)))
    counts = scanner.count_staging(result.refresh_run_id)
    first_page = scanner.list_staging(result.refresh_run_id, limit=2, offset=0)
    second_page = scanner.list_staging(result.refresh_run_id, limit=2, offset=2)

    assert counts["total"] == 5
    assert len(first_page) == len(second_page) == 2
    assert first_page[0]["staging_id"] != second_page[0]["staging_id"]
    assert progress[-1] == ("Comparing OCD text records against Text Master", 5, 5)
