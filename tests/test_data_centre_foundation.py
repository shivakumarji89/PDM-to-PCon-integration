"""Isolated tests for the Data Centre SQLite foundation and Text Master domain."""
import sqlite3
import pytest
from data_centre.domains.text_master import ConcurrencyError, DuplicateTextError, InvalidTextEntryError, TextCategory, TextMasterService, TextMasterStatus
from data_centre.storage.database import DataCentreDatabase, UnsupportedSchemaVersionError

@pytest.fixture
def service(tmp_path):
    return TextMasterService(DataCentreDatabase(tmp_path / "data-centre" / "master.sqlite3"))

def test_store_is_created_and_migrated(service):
    assert service.database.path.is_file()
    with service.database.read_connection() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"text_master_entries", "text_source_occurrences", "audit_events", "refresh_runs"} <= tables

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
    assert result == {"created": 0, "updated": 0, "unchanged": 1}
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
