"""Source-stage design inventory: a read-only projection of the one authoritative StudioProject."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from models.oap_studio.model import SourceKind
from models.oap_studio.studio import StudioProject
from services.oap_studio import design_actions, design_edit as de, studio_store
from services.oap_studio.design_inventory import design_inventory
from services.oap_studio.oap_tables import generate_tables
from services.oap_studio.oap_tables.schema import TABLE_ORDER
from services.oap_studio.session import StudioSession
from tests.oap_studio.e2e_fixtures import make_session, pick
from tests.oap_studio.tables_fixtures import kitchen_sink
from ui.oap_studio import tabs
from ui.pages.oap_studio_page import OapStudioPage

REQUIRED = {"types", "interactors", "actions", "choices", "lists", "objects", "texts", "images", "propedits",
            "propchanges", "dimchanges", "methodcalls", "messages", "other"}


@pytest.fixture
def session(tmp_path):
    s = make_session(tmp_path)
    s.new_project("Inv", "mk", "demo", ("en",))
    return s


def snapshot(studio):
    return json.dumps(studio_store.to_dict(studio), sort_keys=True)


def test_all_required_categories_are_listed_with_native_ids():
    project, design = kitchen_sink()
    studio = StudioProject(project, design)
    inv = design_inventory(studio)
    assert {c.key for c in inv.categories} == REQUIRED
    assert inv.counts["interactors"] == len(design.interactors)
    assert inv.counts["actions"] == len(design.actions)
    assert inv.counts["choices"] == inv.counts["lists"] == len(design.choices)
    assert inv.counts["texts"] == len(design.texts)
    assert inv.counts["objects"] == len(design.objects)
    for category in inv.categories:
        for row in category.rows:
            assert row.cells[0] == row.record_id
            assert len(row.cells) == len(category.columns)


def test_inventory_is_read_only_and_does_not_change_export():
    project, design = kitchen_sink()
    studio = StudioProject(project, design)
    before, files = snapshot(studio), generate_tables(project, design).files
    design_inventory(studio)
    assert snapshot(studio) == before
    assert generate_tables(project, design).files == files


def test_row_details_come_from_the_model():
    project, design = kitchen_sink()
    inv = design_inventory(StudioProject(project, design))
    ia = next(iter(design.interactors.values()))
    row = next(r for r in inv.category("interactors").rows if r.record_id == ia.id)
    assert ia.symbol_type.value in row.cells and ia.symbol_size.value in row.cells
    for action_id in ia.actions:
        assert action_id in row.cells[5]
    action = next(iter(design.actions.values()))
    arow = next(r for r in inv.category("actions").rows if r.record_id == action.id)
    assert arow.cells[2] == action.kind.value
    choice = next(iter(design.choices.values()))
    crow = next(r for r in inv.category("choices").rows if r.record_id == choice.id)
    assert crow.cells[3] == choice.list_id and crow.cells[4] == str(len(choice.items))
    lrow = next(r for r in inv.category("lists").rows if r.record_id == choice.list_id)
    assert lrow.cells[4] == choice.id


def test_provisioning_updates_inventory_with_standard_lifecycle(session):
    assert design_inventory(session.studio).category("interactors").count == 0
    session.add_type("T_Chair")
    inv = design_inventory(session.studio)
    ids = design_actions.standard_type_ids("T_Chair")
    interactors = {r.record_id: r for r in inv.category("interactors").rows}
    for interactor_id, action_id in ids.values():
        assert interactors[interactor_id].lifecycle == "standard"
        assert interactors[interactor_id].cells[6] == "T_Chair"
        assert {r.record_id: r for r in inv.category("actions").rows}[action_id].lifecycle == "standard"
    type_row = inv.category("types").rows[0]
    assert type_row.cells[5] == "Provisioned" and type_row.resolved
    assert not inv.missing
    assert inv.category("choices").count == inv.category("lists").count == 1
    assert next(iter(inv.category("lists").rows)).lifecycle == "standard"


def test_missing_standard_record_is_reported_and_customized_removal_is_not_recreated(session):
    session.add_type("T_Chair")
    design = session.studio.design
    iid, aid = design_actions.standard_type_ids("T_Chair")["DELETE"]
    design.type_interactors["T_Chair"].remove(iid)
    inv = design_inventory(session.studio)
    assert any(iid in m for m in inv.missing)
    assert inv.category("types").rows[0].cells[5].startswith("Incomplete")
    # A deliberate removal in a customized structure is reported but never recreated.
    de.mark_customized(design, "type", "T_Chair")
    session._provision_type_design(session.studio, "T_Chair")      # provisioner re-run
    inv = design_inventory(session.studio)
    assert not inv.missing
    assert inv.category("types").rows[0].cells[5].startswith("Customized")
    assert de.record_lifecycle(design, "type", "T_Chair") == "customized"


def test_customized_records_are_preserved_and_labelled(session):
    session.add_type("T_Chair")
    design = session.studio.design
    iid, aid = design_actions.standard_type_ids("T_Chair")["EDIT"]
    de.set_action_condition(design, aid, "1 = 1")
    session._provision_type_design(session.studio, "T_Chair")
    inv = design_inventory(session.studio)
    row = next(r for r in inv.category("actions").rows if r.record_id == aid)
    assert row.lifecycle == "customized" and row.cells[5] == "1 = 1"
    assert design.actions[aid].condition == "1 = 1"


def test_unresolved_relationship_is_flagged_without_mutating(session):
    session.add_type("T_Chair")
    design = session.studio.design
    iid, aid = design_actions.standard_type_ids("T_Chair")["EDIT"]
    del design.actions[aid]                                    # dangling action reference on the interactor
    before = snapshot(session.studio)
    inv = design_inventory(session.studio)
    assert not next(r for r in inv.category("interactors").rows if r.record_id == iid).resolved
    assert snapshot(session.studio) == before


def test_source_refresh_and_type_removal_update_inventory(session):
    ocd, mt = session.hub.ocd, session.hub.metatype
    added, _ = session.add_articles([pick(mt, "hmx", "layout", "MT_Desk")])
    inv = design_inventory(session.studio)
    desk = next(r for r in inv.category("types").rows if r.record_id.endswith("Desk"))
    assert "METATYPE" in desk.cells[2] and desk.cells[5] == "Provisioned"      # source-derived and provisioned
    session.add_type("T_Chair")
    assert design_inventory(session.studio).category("types").count == 2
    session.remove_type("T_Chair")
    assert [r.record_id for r in design_inventory(session.studio).category("types").rows] == [desk.record_id]


# ---------------------------------------------------------------------------------------- UI projection
@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def test_types_tab_shows_inventory_and_follows_model(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    session = make_session(tmp_path)
    page = OapStudioPage(None, None, session)
    session.new_project("Inv", "mk", "demo", ("en",))
    session.add_type("T_Chair")
    page.refresh_all()
    tab = page.types_tab
    combo = tab.inventory_category
    assert combo.count() == len(REQUIRED)
    texts = [combo.itemText(i) for i in range(combo.count())]
    assert "Interactors (4)" in texts and "OAP types (1)" in texts

    combo.setCurrentIndex(combo.findData("interactors"))
    table = tab.inventory_table
    assert table.rowCount() == 4
    headers = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
    assert headers[:3] == ["ID", "Name", "Symbol"]
    assert {table.item(r, 6).text() for r in range(4)} == {"T_Chair"}
    assert "4 standard" in tab.inventory_summary.text()

    # Double-click routing from Source inventory opens the existing Design editor.
    first_id = table.item(0, 0).text()
    tab._open_inventory_record(0, 0)
    assert page.tabs.currentWidget() is page.design_tab
    assert page.design_tab.sections.currentIndex() == 0
    assert page.design_tab.ia_table.currentRow() >= 0
    assert page.design_tab.ia_table.item(page.design_tab.ia_table.currentRow(), 0).text() == first_id

    # An edit through the canonical service plus the page refresh is visible without reopening.
    iid, aid = design_actions.standard_type_ids("T_Chair")["ADD"]
    de.set_action_condition(session.studio.design, aid, "x = 1")
    session.touch()
    page.refresh_all()
    combo.setCurrentIndex(combo.findData("actions"))
    row = next(r for r in range(table.rowCount()) if table.item(r, 0).text() == aid)
    assert table.item(row, 5).text() == "x = 1" and table.item(row, 6).text() == "customized"
    page.deleteLater()
