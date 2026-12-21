import pytest

from data_centre.storage.database import DataCentreDatabase
from data_centre.domains.standardisation import StandardisationRepository


def _repository(tmp_path):
    return StandardisationRepository(DataCentreDatabase(tmp_path / "standards.sqlite3"))


def test_create_edit_approve_and_archive_are_audited_with_revisions(tmp_path):
    repo = _repository(tmp_path)
    standard_id = repo.create_draft(
        category="option_value", standard_text="Dark Grey", notes="Initial note"
    )
    created = repo.get(standard_id)
    assert created["status"] == "draft"
    assert created["revision"] == 1

    updated = repo.update_draft(
        standard_id, standard_text="Dark Gray", notes="Reviewed spelling",
        expected_revision=1,
    )
    assert updated["standard_text"] == "Dark Gray"
    assert updated["revision"] == 2
    assert updated["notes"] == "Reviewed spelling"

    repo.approve(standard_id)
    approved = repo.get(standard_id)
    assert approved["status"] == "approved"
    assert approved["revision"] == 3
    assert approved["approved_at"]

    repo.archive(standard_id)
    archived = repo.get(standard_id)
    assert archived["status"] == "archived"
    assert archived["revision"] == 4

    actions = {event["action"] for event in repo.history(standard_id)}
    assert actions == {
        "standard_created", "standard_draft_updated", "standard_approved", "standard_archived"
    }


def test_only_drafts_can_be_edited_and_stale_revision_is_rejected(tmp_path):
    repo = _repository(tmp_path)
    standard_id = repo.create_draft(category="option_name", standard_text="Arm Style")
    repo.update_draft(
        standard_id, standard_text="Arm Style Type", expected_revision=1
    )
    with pytest.raises(ValueError, match="changed since it was opened"):
        repo.update_draft(
            standard_id, standard_text="Arm Style Revised", expected_revision=1
        )
    repo.approve(standard_id)
    with pytest.raises(ValueError, match="Only Draft"):
        repo.update_draft(
            standard_id, standard_text="Cannot Edit", expected_revision=2
        )


def test_duplicate_standard_edit_is_rejected_without_partial_update(tmp_path):
    repo = _repository(tmp_path)
    first = repo.create_draft(category="option_value", standard_text="Dark Oak")
    second = repo.create_draft(category="option_value", standard_text="Light Oak")
    with pytest.raises(ValueError, match="same category"):
        repo.update_draft(
            second, standard_text=" Dark   Oak ", expected_revision=1
        )
    assert repo.get(second)["standard_text"] == "Light Oak"
    assert repo.get(second)["revision"] == 1


def test_import_creates_only_drafts_and_is_atomic(tmp_path):
    repo = _repository(tmp_path)
    result = repo.import_drafts([
        {"category": "property_name", "standard_text": "Seat Height", "notes": "Dimension"},
        {"category": "option_value", "standard_text": "Matte Black", "notes": "Finish"},
    ])
    assert result["created"] == 2
    assert all(repo.get(item)["status"] == "draft" for item in result["standard_ids"])

    with pytest.raises(ValueError, match="duplicates an existing"):
        repo.import_drafts([
            {"category": "option_value", "standard_text": "New Finish"},
            {"category": "option_value", "standard_text": "Matte Black"},
        ])
    assert repo.list_master()["total"] == 2


def test_import_rejects_duplicate_rows_and_invalid_categories(tmp_path):
    repo = _repository(tmp_path)
    with pytest.raises(ValueError, match="duplicate standard in the import file"):
        repo.import_drafts([
            {"category": "option_value", "standard_text": "Black"},
            {"category": "option_value", "standard_text": " black "},
        ])
    with pytest.raises(ValueError, match="Unsupported standardisation category"):
        repo.import_drafts([
            {"category": "unknown", "standard_text": "Black"},
        ])
    assert repo.list_master()["total"] == 0


def test_archived_standard_is_not_automatically_reactivated(tmp_path):
    repo = _repository(tmp_path)
    standard_id = repo.create_draft(category="property_name", standard_text="Seat Width")
    repo.archive(standard_id)
    with pytest.raises(ValueError, match="Only Draft"):
        repo.approve(standard_id)
    assert repo.get(standard_id)["status"] == "archived"


def test_schema_v6_migrates_existing_standards_without_losing_them(tmp_path):
    import sqlite3
    from data_centre.storage.database import _MIGRATIONS, SCHEMA_VERSION

    path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(path)
    for version in range(1, 7):
        for statement in _MIGRATIONS[version]:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {version}")
    connection.execute(
        """INSERT INTO standardisation_master
        (standard_id, category, standard_text, comparison_key, status, notes,
         created_at, updated_at, approved_at)
        VALUES ('legacy-1', 'option_value', 'Legacy Black', 'legacy black',
                'draft', 'keep me', '2026-01-01', '2026-01-01', NULL)"""
    )
    connection.commit()
    connection.close()

    database = DataCentreDatabase(path)
    database.initialize()
    repository = StandardisationRepository(database)
    legacy = repository.get("legacy-1")
    assert SCHEMA_VERSION == 10
    assert legacy["standard_text"] == "Legacy Black"
    assert legacy["notes"] == "keep me"
    assert legacy["revision"] == 1
    assert legacy["created_by"] == "Workbench User"
    assert legacy["updated_by"] == "Workbench User"
    assert list(tmp_path.glob("legacy.sqlite3.pre-migration-*.bak"))
