"""Full / Incremental refresh reconciliation: the source-record lifecycle."""
import json
import sqlite3
from pathlib import Path

import pytest

from core.config import AppConfig
from data_centre.domains.text_master import (
    TextCategory, TextMasterScanService, TextMasterService, TextSourceRecord,
)
from data_centre.domains.text_master.ocd_classification import OcdClassificationRepository
from data_centre.domains.text_master.ocd_repository_loader import (
    OcdRepositorySeries, OcdRepositoryTextSourceLoader,
)
from data_centre.storage.database import DataCentreDatabase, SCHEMA_VERSION, _MIGRATIONS
from test_data_centre_ocd_source_loader import _repository

SCOPE = {"source_system": "OCD", "series": [{"series_id": "S1"}]}


@pytest.fixture
def service(tmp_path):
    return TextMasterService(DataCentreDatabase(tmp_path / "dc" / "master.sqlite3"))


@pytest.fixture
def scanner(service):
    return TextMasterScanService(service.database)


def rec(text, entity="P1", category=TextCategory.PROPERTY_NAME, series="S1", context=None):
    return TextSourceRecord(
        category=category, source_text=text, source_system="OCD", series_id=series,
        source_entity_type="ocd_propertytext", source_entity_id=f"{category.value}:{entity}",
        source_field="en", manufacturer="HM", series_name=series,
        source_context=context or {"references": [
            {"article_nr": "A1", "prop_class": "C", "property_id": entity, "textnr": entity}]},
    )


def batch():
    return [rec("Width", "P1"), rec("Height", "P2"), rec("Depth", "P3")]


def rows(service, sql, *args):
    with service.database.read_connection() as connection:
        return [dict(r) for r in connection.execute(sql, args).fetchall()]


def check_invariants(result):
    assert result.scanned_count == (
        result.new_source_count + result.changed_source_count + result.recognised_source_count)
    assert result.staged_count + result.unchanged_source_count <= result.scanned_count
    assert result.staged_count <= result.scanned_count


# ------------------------------------------------------------- A. idempotency
def test_unchanged_incremental_scans_are_idempotent_and_do_not_duplicate_candidates(service, scanner):
    first = scanner.scan(batch(), mode="full", scope=SCOPE)
    assert (first.new_source_count, first.staged_count, first.unchanged_source_count) == (3, 3, 0)
    check_invariants(first)
    before = rows(service, "SELECT * FROM text_source_observations ORDER BY source_occurrence_key")
    assert len(before) == 3 and all(r["is_active"] == 1 for r in before)

    for _ in range(2):
        again = scanner.scan(batch(), mode="incremental", scope=SCOPE)
        check_invariants(again)
        assert (again.scanned_count, again.staged_count, again.unchanged_source_count) == (3, 0, 3)
        assert (again.new_source_count, again.changed_source_count, again.removed_source_count) == (0, 0, 0)
        assert again.recognised_source_count == 3 and not again.input_issues
        assert scanner.count_staging(again.refresh_run_id)["total"] == 0

    after = rows(service, "SELECT * FROM text_source_observations ORDER BY source_occurrence_key")
    assert [r["source_occurrence_key"] for r in after] == [r["source_occurrence_key"] for r in before]
    assert [r["first_seen_at"] for r in after] == [r["first_seen_at"] for r in before]
    assert all(r["last_refresh_run_id"] != first.refresh_run_id for r in after)
    assert rows(service, "SELECT COUNT(*) AS n FROM text_scan_staging")[0]["n"] == 3
    # Changes are audited, steady-state scans add no ledger audit noise.
    assert not rows(service, "SELECT 1 FROM audit_events WHERE entity_type = 'text_source_observation'")


def test_full_refresh_restages_everything_but_recognises_existing_records(service, scanner):
    scanner.scan(batch(), mode="full", scope=SCOPE)
    full = scanner.scan(batch(), mode="full", scope=SCOPE)
    check_invariants(full)
    assert (full.staged_count, full.unchanged_source_count, full.recognised_source_count) == (3, 0, 3)
    assert rows(service, "SELECT COUNT(*) AS n FROM text_source_observations")[0]["n"] == 3


def test_identical_text_in_distinct_locations_is_not_merged(service, scanner):
    result = scanner.scan([rec("Width", "P1"), rec("Width", "P2")], scope=SCOPE)
    assert result.new_source_count == 2
    assert rows(service, "SELECT COUNT(*) AS n FROM text_source_observations")[0]["n"] == 2


def test_mapped_occurrences_stay_active_across_repeated_incremental_scans(service, scanner):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    first = scanner.scan([rec("Width")], scope=SCOPE)
    scanner.apply_exact_matches(first.refresh_run_id)
    occurrence = rows(service, "SELECT * FROM text_source_occurrences")[0]
    for _ in range(2):
        again = scanner.scan([rec("Width")], mode="incremental", scope=SCOPE)
        assert (again.unchanged_source_count, again.removed_source_count, again.staged_count) == (1, 0, 0)
    after = rows(service, "SELECT * FROM text_source_occurrences")
    assert len(after) == 1 and after[0]["source_occurrence_id"] == occurrence["source_occurrence_id"]
    assert after[0]["is_active"] == 1 and service.statistics()["occurrences"] == 1


# ------------------------------------------------------ B. new / changed records
def test_new_record_is_detected_and_only_it_is_staged(service, scanner):
    scanner.scan(batch(), scope=SCOPE)
    result = scanner.scan(batch() + [rec("Weight", "P4")], mode="incremental", scope=SCOPE)
    check_invariants(result)
    assert (result.new_source_count, result.staged_count, result.unchanged_source_count) == (1, 1, 3)
    assert [r["source_text"] for r in scanner.list_staging(result.refresh_run_id)] == ["Weight"]


def test_changed_text_is_updated_in_place_staged_and_audited(service, scanner):
    scanner.scan(batch(), scope=SCOPE)
    key = rows(service, "SELECT source_occurrence_key FROM text_source_observations WHERE source_text='Width'")[0]
    changed = [rec("Overall Width", "P1"), rec("Height", "P2"), rec("Depth", "P3")]
    result = scanner.scan(changed, mode="incremental", scope=SCOPE)
    check_invariants(result)
    assert (result.changed_source_count, result.staged_count, result.unchanged_source_count) == (1, 1, 2)
    updated = rows(service, "SELECT * FROM text_source_observations")
    assert len(updated) == 3
    row = next(r for r in updated if r["source_occurrence_key"] == key["source_occurrence_key"])
    assert row["source_text"] == "Overall Width"
    event = rows(service, "SELECT * FROM audit_events WHERE action = 'source_observation_changed'")[0]
    assert json.loads(event["before_json"])["source_text"] == "Width"
    assert json.loads(event["after_json"])["source_text"] == "Overall Width"


def test_changed_lineage_is_detected_even_when_text_is_unchanged(service, scanner):
    scanner.scan(batch(), scope=SCOPE)
    moved = {"references": [{"article_nr": "A9", "prop_class": "OTHER", "property_id": "P1", "textnr": "P1"}]}
    result = scanner.scan([rec("Width", "P1", context=moved), rec("Height", "P2"), rec("Depth", "P3")],
                          mode="incremental", scope=SCOPE)
    assert (result.changed_source_count, result.staged_count) == (1, 1)
    event = rows(service, "SELECT * FROM audit_events WHERE action = 'source_observation_changed'")[0]
    assert json.loads(event["before_json"])["source_context"]["references"][0]["article_nr"] == "A1"
    assert json.loads(event["after_json"])["source_context"]["references"][0]["article_nr"] == "A9"
    stage = scanner.list_staging(result.refresh_run_id)[0]
    assert stage["source_context"]["references"][0]["prop_class"] == "OTHER"


def test_mapped_occurrence_with_changed_lineage_is_restaged_for_review(service, scanner):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    first = scanner.scan([rec("Width")], scope=SCOPE)
    scanner.apply_exact_matches(first.refresh_run_id)
    moved = {"references": [{"article_nr": "A9", "prop_class": "X", "property_id": "P1", "textnr": "P1"}]}
    result = scanner.scan([rec("Width", context=moved)], mode="incremental", scope=SCOPE)
    assert (result.changed_source_count, result.staged_count, result.unchanged_source_count) == (1, 1, 0)
    assert scanner.list_staging(result.refresh_run_id)[0]["review_status"] == "pending"
    assert rows(service, "SELECT COUNT(*) AS n FROM text_source_occurrences")[0]["n"] == 1


def test_reclassification_supersedes_old_category_and_stages_the_new_one(service, scanner):
    scanner.scan([rec("Frame", "P7", TextCategory.PROPERTY_NAME)], scope=SCOPE)
    result = scanner.scan([rec("Frame", "P7", TextCategory.OPTION_NAME)], mode="incremental", scope=SCOPE)
    assert (result.new_source_count, result.removed_source_count, result.reclassified_source_count) == (1, 1, 1)
    assert [r["category"] for r in scanner.list_staging(result.refresh_run_id)] == ["option_name"]
    state = {r["category"]: r["is_active"] for r in rows(service, "SELECT * FROM text_source_observations")}
    assert state == {"property_name": 0, "option_name": 1}
    assert rows(service, "SELECT 1 FROM audit_events WHERE action = 'source_observation_reclassified'")


# --------------------------------------------------- C. removed / reactivated
def test_missing_record_is_soft_deactivated_audited_and_reactivated_with_same_identity(service, scanner):
    scanner.scan(batch(), scope=SCOPE)
    keys_before = {r["source_occurrence_key"] for r in rows(service, "SELECT * FROM text_source_observations")}
    removed = scanner.scan(batch()[:2], mode="incremental", scope=SCOPE)
    check_invariants(removed)
    assert (removed.removed_source_count, removed.staged_count, removed.unchanged_source_count) == (1, 0, 2)
    ledger = rows(service, "SELECT * FROM text_source_observations")
    assert len(ledger) == 3 and sum(r["is_active"] for r in ledger) == 2
    assert rows(service, "SELECT 1 FROM audit_events WHERE action = 'source_observation_missing_from_repository'")

    back = scanner.scan(batch(), mode="incremental", scope=SCOPE)
    assert (back.reactivated_source_count, back.removed_source_count, back.new_source_count) == (1, 0, 0)
    assert back.staged_count == 0          # unchanged and still awaiting review: nothing to restage
    ledger = rows(service, "SELECT * FROM text_source_observations")
    assert {r["source_occurrence_key"] for r in ledger} == keys_before
    assert all(r["is_active"] == 1 for r in ledger)
    assert rows(service, "SELECT 1 FROM audit_events WHERE action = 'source_observation_reactivated'")


def test_mapped_occurrence_removal_and_reactivation_keep_original_occurrence_id(service, scanner):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    first = scanner.scan([rec("Width")], scope=SCOPE)
    scanner.apply_exact_matches(first.refresh_run_id)
    occurrence_id = rows(service, "SELECT source_occurrence_id FROM text_source_occurrences")[0]["source_occurrence_id"]
    removed = scanner.scan([], mode="incremental", scope=SCOPE)
    assert removed.removed_source_count == 1 and service.statistics()["occurrences"] == 0
    restored = scanner.scan([rec("Width")], mode="incremental", scope=SCOPE)
    assert restored.reactivated_source_count == 1 and restored.removed_source_count == 0
    after = rows(service, "SELECT * FROM text_source_occurrences")
    assert len(after) == 1 and after[0]["source_occurrence_id"] == occurrence_id and after[0]["is_active"] == 1


def test_incomplete_scans_never_trigger_removals(service, scanner):
    scanner.scan(batch(), scope=SCOPE)
    bad = TextSourceRecord(TextCategory.PROPERTY_NAME, "  ", "OCD", "S1", "t", "e", "en")
    with_issue = scanner.scan(batch()[:1] + [bad], mode="incremental", scope=SCOPE)
    assert with_issue.input_issues and with_issue.removed_source_count == 0
    no_removals = scanner.scan([], mode="incremental", scope={**SCOPE, "allow_removals": False})
    assert no_removals.removed_source_count == 0
    no_scope = scanner.scan([], mode="incremental")
    assert no_scope.removed_source_count == 0
    assert all(r["is_active"] == 1 for r in rows(service, "SELECT * FROM text_source_observations"))


def test_removal_is_limited_to_the_scanned_series(service, scanner):
    scanner.scan([rec("Width", "P1", series="S1"), rec("Width", "P1", series="S2")],
                 scope={"source_system": "OCD", "series": [{"series_id": "S1"}, {"series_id": "S2"}]})
    result = scanner.scan([], mode="incremental", scope=SCOPE)
    assert result.removed_source_count == 1
    state = {r["series_id"]: r["is_active"] for r in rows(service, "SELECT * FROM text_source_observations")}
    assert state == {"S1": 0, "S2": 1}


# ------------------------------------------- D. Text Master state interaction
def test_pending_candidate_is_requeued_when_text_master_now_has_an_exact_match(service, scanner):
    scanner.scan([rec("Width")], scope=SCOPE)
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    result = scanner.scan([rec("Width")], mode="incremental", scope=SCOPE)
    assert (result.staged_count, result.exact_match_count, result.unchanged_source_count) == (1, 1, 0)
    assert result.recognised_source_count == 1
    assert scanner.apply_exact_matches(result.refresh_run_id) == 1


def test_rejected_candidate_is_not_requeued_while_source_is_unchanged(service, scanner):
    first = scanner.scan([rec("Width")], scope=SCOPE)
    scanner.reject(scanner.list_staging(first.refresh_run_id)[0]["staging_id"])
    result = scanner.scan([rec("Width")], mode="incremental", scope=SCOPE)
    assert (result.staged_count, result.unchanged_source_count) == (0, 1)
    changed = scanner.scan([rec("Width v2")], mode="incremental", scope=SCOPE)
    assert (changed.changed_source_count, changed.staged_count) == (1, 1)


def test_existing_draft_is_offered_as_candidate_not_duplicated_or_auto_approved(service, scanner):
    service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    result = scanner.scan([rec("Width")], scope=SCOPE)
    stage = scanner.list_staging(result.refresh_run_id)[0]
    assert stage["classification"] == "new_candidate" and stage["review_status"] == "pending"
    assert service.statistics()["total"] == 1 and service.statistics()["approved"] == 0


def test_same_text_in_different_categories_stays_separate(service, scanner):
    result = scanner.scan([rec("Frame", "P1", TextCategory.PROPERTY_NAME),
                           rec("Frame", "P2", TextCategory.OPTION_NAME)], scope=SCOPE)
    assert {r["category"] for r in scanner.list_staging(result.refresh_run_id)} == {
        "property_name", "option_name"}
    assert rows(service, "SELECT COUNT(*) AS n FROM text_source_observations")[0]["n"] == 2


# ----------------------------------------------------------- E. integrity
def test_failed_run_save_leaves_ledger_and_occurrences_untouched(service, scanner, monkeypatch):
    scanner.scan(batch(), scope=SCOPE)
    before = rows(service, "SELECT * FROM text_source_observations ORDER BY source_occurrence_key")
    original = scanner.staging.save_scan
    changed = [rec("Overall Width", "P1"), rec("Height", "P2"), rec("Depth", "P3")]
    monkeypatch.setattr(scanner.staging, "save_scan",
                        lambda mode, scope, staged_rows, summary, **kw: original(
                            mode, scope, [{"bad": 1}], summary, **kw))
    with pytest.raises(Exception):
        scanner.scan(changed, mode="incremental", scope=SCOPE)
    after = rows(service, "SELECT * FROM text_source_observations ORDER BY source_occurrence_key")
    assert after == before
    assert rows(service, "SELECT COUNT(*) AS n FROM refresh_runs")[0]["n"] == 1


def test_legacy_mapping_without_ledger_row_is_adopted_not_restaged(service, scanner):
    master = service.create_draft(TextCategory.PROPERTY_NAME, "Width")
    service.approve(master.master_text_id, 1)
    first = scanner.scan([rec("Width")], scope=SCOPE)
    scanner.apply_exact_matches(first.refresh_run_id)
    with service.database.transaction() as connection:
        connection.execute("DELETE FROM text_source_observations")
    result = scanner.scan([rec("Width")], mode="incremental", scope=SCOPE)
    assert (result.staged_count, result.unchanged_source_count, result.new_source_count) == (0, 1, 0)
    assert rows(service, "SELECT COUNT(*) AS n FROM text_source_observations")[0]["n"] == 1


def test_schema_v3_database_migrates_to_current_schema_keeping_existing_data(tmp_path):
    path = tmp_path / "v3.sqlite3"
    connection = sqlite3.connect(path)
    for version in (1, 2, 3):
        for statement in _MIGRATIONS[version]:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {version}")
    connection.execute(
        "INSERT INTO ocd_classification_overrides VALUES ('o1','HM','range','C1','Option','',"
        "'t','t','u',1)")
    connection.commit()
    connection.close()
    database = DataCentreDatabase(path)
    database.initialize()
    with database.read_connection() as migrated:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert migrated.execute("SELECT COUNT(*) FROM text_source_observations").fetchone()[0] == 0
        assert migrated.execute("SELECT category FROM ocd_classification_overrides").fetchone()[0] == "Option"
    assert list(path.parent.glob("v3.sqlite3.pre-migration-*.bak"))


# ----------------------------------------- F. OCD repository + classification
def _group(db, name="AERON"):
    return OcdRepositorySeries(f"HM:range:{name}", name, "HM", "range", db, 1)


def _ocd_scan(scanner, db, overrides, mode):
    loaded = OcdRepositoryTextSourceLoader(AppConfig(), class_overrides=overrides).load_records([_group(db)])
    scope = {"source_system": "OCD", "series": [{"series_id": "HM:range:AERON"}]}
    result = scanner.scan(loaded.records, mode=mode, scope=scope)
    return result, {(r["category"], r["source_text"]) for r in scanner.list_staging(result.refresh_run_id, 1000)}


def test_ocd_unchanged_incremental_and_classification_changes(tmp_path):
    db = _repository(tmp_path)
    database = DataCentreDatabase(tmp_path / "dc" / "master.sqlite3")
    scanner = TextMasterScanService(database)
    repo = OcdClassificationRepository(database)

    full, staged = _ocd_scan(scanner, db, repo.list_overrides(), "full")
    assert full.staged_count == full.new_source_count == full.scanned_count > 0
    again, staged_again = _ocd_scan(scanner, db, repo.list_overrides(), "incremental")
    assert (again.staged_count, again.unchanged_source_count, again.removed_source_count) == (0, full.scanned_count, 0)
    third, _ = _ocd_scan(scanner, db, repo.list_overrides(), "incremental")
    assert third.staged_count == 0 and third.unchanged_source_count == full.scanned_count
    assert ("property_name", "Overall Width") in staged

    # Attribute -> Option: old category superseded, new category staged, nothing else restaged.
    repo.apply_changes([("HM", "range", "CLASS_A", "Option")])
    moved, staged_moved = _ocd_scan(scanner, db, repo.list_overrides(), "incremental")
    assert ("option_name", "Overall Width") in staged_moved
    assert not any(c == "property_name" for c, _ in staged_moved)
    assert moved.reclassified_source_count >= 1 and moved.removed_source_count >= 1
    assert moved.staged_count == moved.new_source_count
    check_invariants(moved)

    # Attribute -> Excluded: nothing is staged for that class and its records are deactivated.
    repo.apply_changes([("HM", "range", "CLASS_A", "Excluded")])
    excluded, staged_excluded = _ocd_scan(scanner, db, repo.list_overrides(), "incremental")
    assert not any(t in {"Overall Width", "Wide"} for _, t in staged_excluded)
    assert excluded.removed_source_count >= 1 and excluded.new_source_count == 0
    active = rows_for(database, "SELECT source_text FROM text_source_observations WHERE is_active = 1")
    assert "Overall Width" not in {r["source_text"] for r in active}

    # Back to the original: reactivated, stable identity, unchanged afterwards.
    repo.clear_override("HM", "range", "CLASS_A")
    back, _ = _ocd_scan(scanner, db, repo.list_overrides(), "incremental")
    assert back.reactivated_source_count >= 1
    settled, _ = _ocd_scan(scanner, db, repo.list_overrides(), "incremental")
    assert settled.staged_count == 0 and settled.removed_source_count == 0


def rows_for(database, sql):
    with database.read_connection() as connection:
        return [dict(r) for r in connection.execute(sql).fetchall()]
