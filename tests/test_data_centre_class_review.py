"""OCD class classification and review: aggregation, persistence, refresh and dialog."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox

from core.config import AppConfig
from data_centre.domains.text_master import TextMasterScanService
from data_centre.domains.text_master.models import TextCategory
from data_centre.domains.text_master.ocd_classification import (
    OcdClassificationRepository, aggregate_class_report,
)
from data_centre.domains.text_master.ocd_repository_loader import (
    OcdRepositorySeries, OcdRepositoryTextSourceLoader,
)
from data_centre.storage.database import DataCentreDatabase
from test_data_centre_ocd_source_loader import _repository, _write
from ui import data_centre_window as window


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def database(tmp_path):
    return DataCentreDatabase(tmp_path / "dc" / "master.sqlite3")


def _item(manufacturer="HM", program="aeron", series="AERON", class_id="CLASS_A",
          category="Attribute", **extra):
    base = {
        "manufacturer": manufacturer, "program": program, "series_id": f"{manufacturer}:{program}:{series}",
        "series_name": series, "class_id": class_id, "category": category,
        "descriptions": [f"{class_id} text"], "article_count": 2, "property_count": 3,
        "value_count": 5, "is_overridden": False, "automatic_category": category,
    }
    base.update(extra)
    return base


def _report():
    return [
        _item(class_id="C_ATTR", category="Attribute"),
        _item(class_id="C_OPT", category="Option"),
        _item(class_id="C_UNK", category="Unclassified"),
        _item(series="OTHER", class_id="C_ATTR", category="Attribute", article_count=4),
        _item(manufacturer="KN", program="aeron", series="K1", class_id="C_ATTR",
              category="Excluded"),  # same class ID, different manufacturer
        _item(program="other", series="P2", class_id="C_ATTR", category="Option"),
        _item(class_id="C_NODESC", category="Option", descriptions=[]),
    ]


# ---------------------------------------------------------------- aggregation
def test_aggregation_is_one_row_per_scope_and_totals_reconcile():
    rows, per_series = aggregate_class_report(_report())
    keys = [(r["manufacturer"], r["program"], r["class_id"]) for r in rows]
    assert len(keys) == len(set(keys)) == 6
    shared = {k for k in keys if k[2] == "C_ATTR"}
    assert shared == {("HM", "aeron", "C_ATTR"), ("KN", "aeron", "C_ATTR"), ("HM", "other", "C_ATTR")}
    hm = next(r for r in rows if (r["manufacturer"], r["program"], r["class_id"]) == ("HM", "aeron", "C_ATTR"))
    assert hm["series"] == ["AERON", "OTHER"] and hm["article_count"] == 6
    assert hm["property_count"] == 3 and hm["value_count"] == 5
    counts = {c: sum(1 for r in rows if r["category"] == c)
              for c in ("Attribute", "Option", "Excluded", "Unclassified")}
    assert sum(counts.values()) == len(rows)
    assert counts == {"Attribute": 1, "Option": 3, "Excluded": 1, "Unclassified": 1}
    aeron = per_series[("HM", "aeron", "AERON")]
    assert aeron == {"Attribute": 1, "Option": 2, "Excluded": 0, "Unclassified": 1}
    assert sum(sum(v.values()) for v in per_series.values()) == len(_report())


def test_aggregation_overlays_saved_override_only_on_its_own_scope():
    rows, per_series = aggregate_class_report(_report(), {("HM", "aeron", "C_ATTR"): "Excluded"})
    by_key = {(r["manufacturer"], r["program"], r["class_id"]): r for r in rows}
    assert by_key[("HM", "aeron", "C_ATTR")]["category"] == "Excluded"
    assert by_key[("HM", "aeron", "C_ATTR")]["saved"] == "Excluded"
    assert by_key[("KN", "aeron", "C_ATTR")]["category"] == "Excluded"
    assert by_key[("KN", "aeron", "C_ATTR")]["saved"] is None
    assert by_key[("HM", "other", "C_ATTR")]["category"] == "Option"
    assert per_series[("HM", "aeron", "OTHER")]["Excluded"] == 1


def test_series_disagreeing_automatically_stay_unclassified_and_flagged():
    rows, _ = aggregate_class_report([
        _item(series="S1", class_id="X", category="Attribute"),
        _item(series="S2", class_id="X", category="Option"),
    ])
    assert rows[0]["category"] == "Unclassified" and rows[0]["conflict"] is True


def test_missing_metadata_is_reported_not_substituted():
    rows, _ = aggregate_class_report([_item(manufacturer="", series="", class_id="C1")])
    assert rows[0]["missing"] == ["manufacturer", "series"]
    assert rows[0]["manufacturer"] == ""


def test_override_clearing_falls_back_to_automatic_category():
    rows, _ = aggregate_class_report([_item(
        class_id="X", category="Option", automatic_category="Unclassified", is_overridden=True,
    )])
    assert rows[0]["category"] == "Unclassified" and rows[0]["automatic"] == "Unclassified"


# ---------------------------------------------------------------- persistence
def test_changes_are_atomic_scoped_audited_and_survive_restart(database):
    repo = OcdClassificationRepository(database)
    repo.apply_changes([("HM", "aeron", "C1", "Option"), ("KN", "aeron", "C1", "Attribute")])
    repo.apply_changes([("HM", "aeron", "C1", "Excluded")])
    assert repo.list_overrides() == {
        ("HM", "aeron", "C1"): "Excluded", ("KN", "aeron", "C1"): "Attribute",
    }
    # Atomic: one invalid change rolls back the valid one before it.
    with pytest.raises(ValueError):
        repo.apply_changes([("HM", "aeron", "C2", "Option"), ("HM", "aeron", "C3", "Bogus")])
    assert ("HM", "aeron", "C2") not in repo.list_overrides()
    with database.read_connection() as connection:
        events = connection.execute(
            "SELECT action, before_json, after_json FROM audit_events "
            "WHERE entity_type = 'ocd_classification_override' ORDER BY rowid"
        ).fetchall()
    assert [e["action"] for e in events] == [
        "ocd_classification_override_created", "ocd_classification_override_created",
        "ocd_classification_override_updated",
    ]
    assert '"Option"' in events[2]["before_json"] and '"Excluded"' in events[2]["after_json"]
    # Restart: a fresh database object on the same file sees the decisions.
    restarted = OcdClassificationRepository(DataCentreDatabase(database.path))
    assert restarted.list_overrides()[("HM", "aeron", "C1")] == "Excluded"


def test_clearing_is_audited_and_never_touches_other_scopes(database):
    repo = OcdClassificationRepository(database)
    repo.apply_changes([("HM", "aeron", "C1", "Option"), ("KN", "aeron", "C1", "Option")])
    assert repo.clear_override("HM", "aeron", "C1") == 1
    assert repo.list_overrides() == {("KN", "aeron", "C1"): "Option"}
    with database.read_connection() as connection:
        actions = [r[0] for r in connection.execute(
            "SELECT action FROM audit_events WHERE entity_type = 'ocd_classification_override'")]
    assert "ocd_classification_override_cleared" in actions
    assert repo.apply_changes([("HM", "aeron", "C1", None)])["unchanged"] == 1


def test_conflicting_duplicate_decisions_are_rejected(database):
    repo = OcdClassificationRepository(database)
    with pytest.raises(ValueError):
        repo.apply_changes([("HM", "aeron", "C1", "Option"), ("HM", "aeron", "C1", "Excluded")])
    assert repo.list_overrides() == {}


# ------------------------------------------------- refresh / Text Master staging
def _series(db, name="AERON"):
    return OcdRepositorySeries(f"HM:range:{name}", name, "HM", "range", db, 1)


def _add_vendor_class_data(db):
    # CLASS_VENDOR (description "Custom control") has no automatic classification.
    for table, row in (
        ("ocd_property.csv", ["CLASS_VENDOR", "KNOB", "1", "P8", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""]),
        ("ocd_propertyvalue.csv", ["CLASS_VENDOR", "KNOB", "1", "V8", "", "1", "0", "EQ", "K", "", "", "0", "20200101", "99991231"]),
        ("ocd_propertytext.csv", ["P8", "en", "1", "", "Knob"]),
        ("ocd_propvaluetext.csv", ["V8", "en", "1", "", "Round knob"]),
    ):
        with open(db / table, "a", encoding="latin-1") as handle:
            handle.write(";".join(row) + "\n")


def _staged(database, mode, overrides):
    db = Path(database.path).parent.parent / "range" / "ANY" / "1" / "db"
    loader = OcdRepositoryTextSourceLoader(AppConfig(), class_overrides=overrides)
    loaded = loader.load_records([_series(db)])
    scanner = TextMasterScanService(database)
    result = scanner.scan(loaded.records, mode=mode, scope={"source_system": "OCD"})
    rows = scanner.list_staging(result.refresh_run_id, limit=1000)
    return loaded, {(r["category"], r["source_text"]) for r in rows}, rows


def test_saved_decisions_drive_full_and_incremental_staging(tmp_path):
    db = _repository(tmp_path)
    _add_vendor_class_data(db)
    database = DataCentreDatabase(tmp_path / "dc" / "master.sqlite3")
    repo = OcdClassificationRepository(database)

    loaded, staged, _ = _staged(database, "full", repo.list_overrides())
    assert ("property_name", "Overall Width") in staged          # Attribute
    assert ("option_name", "Frame") in staged                    # Option
    assert not any(text in {"Short label", "Long description", "Polished Trim"}
                   for _, text in staged)                        # Excluded
    assert not any(text in {"Knob", "Round knob"} for _, text in staged)  # Unclassified
    vendor = next(c for c in loaded.classifications if c.class_id == "CLASS_VENDOR")
    assert vendor.category == "Unclassified" and vendor.automatic_category == "Unclassified"

    repo.apply_changes([("HM", "range", "CLASS_VENDOR", "Option"),
                        ("HM", "range", "CLASS_A", "Excluded")])
    restarted = OcdClassificationRepository(DataCentreDatabase(database.path))
    for mode in ("incremental", "full"):
        loaded, staged, rows = _staged(database, mode, restarted.list_overrides())
        assert ("option_name", "Knob") in staged and ("option_value", "Round knob") in staged
        assert not any(text in {"Overall Width", "Wide"} for _, text in staged)
        knob = next(r for r in rows if r["source_text"] == "Knob")
        refs = knob["source_context"]["references"] if "source_context" in knob else None
        if refs is not None:
            assert refs[0]["prop_class"] == "CLASS_VENDOR" and refs[0]["article_nr"] == "A1"
        report = {c.class_id: c for c in loaded.classifications}
        assert report["CLASS_VENDOR"].is_overridden and report["CLASS_A"].category == "Excluded"
        assert report["CLASS_A"].automatic_category == "Attribute"


def test_override_for_other_manufacturer_or_program_is_not_reused(tmp_path):
    db = _repository(tmp_path)
    loader = OcdRepositoryTextSourceLoader(AppConfig(), class_overrides={
        ("KN", "range", "CLASS_VENDOR"): "Option", ("HM", "other", "CLASS_VENDOR"): "Option",
    })
    loaded = loader.load_records([_series(db)])
    vendor = next(c for c in loaded.classifications if c.class_id == "CLASS_VENDOR")
    assert vendor.category == "Unclassified" and not vendor.is_overridden


def test_loader_reports_classes_for_multiple_series_and_missing_descriptions(tmp_path):
    db = _repository(tmp_path)
    (db / "ocd_propclasstext.csv").unlink()
    loader = OcdRepositoryTextSourceLoader(AppConfig())
    loaded = loader.load_records([_series(db, "AERON"), _series(db, "OTHER")])
    assert {c.series_name for c in loaded.classifications} == {"AERON", "OTHER"}
    assert loaded.classification_data_complete is False
    assert all(c.descriptions == () for c in loaded.classifications)


# ------------------------------------------------------------------------ UI
@pytest.fixture
def dialog(app, database, monkeypatch):
    shown = {"info": [], "critical": [], "question": []}
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown["info"].append(a[2]))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: shown["critical"].append(a[2]))
    dlg = window.OcdClassReviewDialog(database, _report())
    dlg.shown = shown
    yield dlg
    dlg.deleteLater()


def _visible(dlg):
    proxy = dlg.proxy
    return [
        [proxy.index(r, c).data() for c in range(8)] for r in range(proxy.rowCount())
    ]


def test_every_class_row_is_fully_populated_with_classification_in_last_column(dialog):
    rows = _visible(dialog)
    assert len(rows) == 6
    for row in rows:
        assert all(cell not in ("", None) for cell in row)
    assert dialog.model.columnCount() == 8
    assert dialog.model.headerData(7, Qt.Orientation.Horizontal) == "Classification"
    first = next(r for r in rows if r[3] == "C_ATTR" and r[0] == "HM" and r[1] == "aeron")
    assert first[2] == "AERON, OTHER" and first[5] == "6" and first[6] == "3 / 5"
    assert first[7] == "Attribute"
    nodesc = next(r for r in rows if r[3] == "C_NODESC")
    assert nodesc[4] == "(no description)"
    assert dialog.summary.text().startswith("Classes discovered: 6")
    assert "Unclassified: 1" in dialog.summary.text()


def test_sorting_keeps_each_class_bound_to_its_own_data(dialog):
    expected = {(r["manufacturer"], r["program"], r["class_id"]): r["category"]
                for r in (dialog.model.row_data(i) for i in range(dialog.model.rowCount()))}
    for column in range(8):
        for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
            dialog.view.sortByColumn(column, order)
            rows = _visible(dialog)
            assert len(rows) == 6
            for row in rows:
                assert expected[(row[0], row[1], row[3])] == row[7]
    dialog.view.sortByColumn(5, Qt.SortOrder.DescendingOrder)
    articles = [int(r[5].replace(",", "")) for r in _visible(dialog)]
    assert articles == sorted(articles, reverse=True)


def test_dropdown_editor_is_in_classification_column_and_edits_only_selected_row(dialog):
    dialog.view.sortByColumn(3, Qt.SortOrder.DescendingOrder)
    target = next(r for r in range(dialog.proxy.rowCount())
                  if dialog.proxy.index(r, 3).data() == "C_UNK")
    index = dialog.proxy.index(target, 7)
    dialog.view.edit(index)
    combo = dialog.view.indexWidget(index)
    assert isinstance(combo, QComboBox)
    assert [combo.itemText(i) for i in range(combo.count())] == ["Attribute", "Option", "Excluded"]
    assert dialog.view.indexWidget(dialog.proxy.index(target, 0)) is None
    combo.setCurrentIndex(combo.findData("Option"))
    combo.activated.emit(combo.currentIndex())
    changed = [r for r in _visible(dialog) if "unsaved" in r[7]]
    assert len(changed) == 1 and changed[0][3] == "C_UNK" and changed[0][7].startswith("Option")
    assert "Unclassified: 0" in dialog.summary.text()
    assert "Option: 4" in dialog.summary.text()


def test_filtering_and_bulk_review_keep_classification_values(dialog):
    dialog.category_filter.setCurrentIndex(dialog.category_filter.findData("Unclassified"))
    assert [r[3] for r in _visible(dialog)] == ["C_UNK"]
    dialog.category_filter.setCurrentIndex(0)
    dialog.search.setText("kn c_attr")
    assert [(r[0], r[3], r[7]) for r in _visible(dialog)] == [("KN", "C_ATTR", "Excluded")]
    dialog.search.setText("")
    dialog.view.selectAll()
    dialog.set_selected("Excluded")
    assert dialog.model.counts()["Excluded"] == 6
    dialog.category_filter.setCurrentIndex(dialog.category_filter.findData("Changed"))
    assert len(_visible(dialog)) == 5      # KN/C_ATTR was already Excluded
    assert dialog.model.counts()["Excluded"] == 6
    assert sum(dialog.model.counts().values()) == dialog.model.rowCount()


def test_save_persists_audits_and_leaves_other_scopes_untouched(dialog, database):
    for r in range(dialog.proxy.rowCount()):
        if dialog.proxy.index(r, 3).data() == "C_UNK":
            dialog.proxy.setData(dialog.proxy.index(r, 7), "Attribute")
    assert dialog.save_button.isEnabled()
    assert dialog.save_mappings() is True
    assert OcdClassificationRepository(database).list_overrides() == {
        ("HM", "aeron", "C_UNK"): "Attribute"}
    assert not dialog.model.has_pending() and not dialog.save_button.isEnabled()
    unk = next(r for r in _visible(dialog) if r[3] == "C_UNK")
    assert unk[7] == "Attribute  (manual)"
    assert dialog.shown["info"] and not dialog.shown["critical"]
    # Revert to automatic via the dropdown choice.
    row = next(i for i in range(dialog.proxy.rowCount()) if dialog.proxy.index(i, 3).data() == "C_UNK")
    choices = dialog.proxy.index(row, 7).data(window._CHOICES_ROLE)
    assert "Automatic" in choices
    dialog.proxy.setData(dialog.proxy.index(row, 7), "Automatic")
    assert dialog.save_mappings() is True
    assert OcdClassificationRepository(database).list_overrides() == {}
    assert next(r for r in _visible(dialog) if r[3] == "C_UNK")[7] == "Unclassified"


def test_reopened_dialog_shows_saved_decision_and_close_prompts_for_unsaved(app, database, monkeypatch):
    OcdClassificationRepository(database).apply_changes([("HM", "aeron", "C_UNK", "Excluded")])
    dlg = window.OcdClassReviewDialog(database, _report())
    assert dlg.model.counts()["Unclassified"] == 0
    dlg.proxy.setData(dlg.proxy.index(0, 7), "Option")
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: asked.append(1) or QMessageBox.StandardButton.Cancel)
    dlg.reject()
    assert asked and dlg.model.has_pending()
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Discard)
    dlg.reject()
    assert OcdClassificationRepository(database).list_overrides() == {
        ("HM", "aeron", "C_UNK"): "Excluded"}
    dlg.deleteLater()


def test_failed_save_reports_error_and_keeps_pending_edits(dialog, monkeypatch):
    dialog.proxy.setData(dialog.proxy.index(0, 7), "Excluded")
    monkeypatch.setattr(dialog.repository, "apply_changes",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    assert dialog.save_mappings() is False
    assert dialog.model.has_pending() and "disk full" in dialog.status.text()
    assert dialog.shown["critical"]


def test_rows_with_missing_scope_metadata_are_visible_but_not_editable(app, database):
    report = [_item(manufacturer="", class_id="C1", category="Unclassified")]
    dlg = window.OcdClassReviewDialog(database, report)
    row = _visible(dlg)[0]
    assert row[0] == "(unknown)" and row[3] == "C1"
    assert not (dlg.proxy.flags(dlg.proxy.index(0, 7)) & Qt.ItemFlag.ItemIsEditable)
    assert "manufacturer" in dlg.proxy.index(0, 0).data(Qt.ItemDataRole.ToolTipRole)
    dlg.deleteLater()


def test_per_series_tab_lists_every_series_with_counts(dialog):
    table = dialog.series_table
    rows = {
        tuple(table.item(r, c).text() for c in range(3)):
        tuple(table.item(r, c).data(Qt.ItemDataRole.DisplayRole) for c in range(3, 7))
        for r in range(table.rowCount())
    }
    assert rows[("HM", "aeron", "AERON")] == (1, 2, 0, 1)
    assert len(rows) == 4
