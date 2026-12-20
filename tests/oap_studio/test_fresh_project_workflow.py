"""Fresh-project end-to-end check of the approved Source -> Design -> Validation/Generation workflow.

Drives the same StudioSession / Design tab a user would. One authoritative model: the Design live tables,
validation and the generated CSV must all describe the same data."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import csv
import io
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from models.oap_studio.model import SourceKind
from services.oap_studio import design_edit as de
from services.oap_studio.generation import EXPECTED_FILES
from services.oap_studio.oap_tables.schema import SCHEMAS, TABLE_ORDER
from services.oap_studio.session import StudioSession
from tests.oap_studio.e2e_fixtures import make_session, pick
from ui.oap_studio import tabs
from ui.pages.oap_studio_page import OapStudioPage

pytestmark = pytest.mark.usefixtures("qapp_offscreen")


@pytest.fixture(scope="module")
def qapp_offscreen():
    yield QApplication.instance() or QApplication([])


def live_rows(tab, stem):
    tab.live_table_selector.setCurrentIndex(tab.live_table_selector.findData(stem))
    tab._fill_live_table()
    return [[tab.live_table.item(r, c).text() for c in range(tab.live_table.columnCount())]
            for r in range(tab.live_table.rowCount())]


def test_fresh_project_source_to_generation_and_reopen(tmp_path, monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    # 1-3 fresh project, articles through the existing source hub (no new connection)
    session = make_session(tmp_path)
    page = OapStudioPage(None, None, session)
    session.new_project("Fresh", "mk", "demo", ("en", "de"))
    session.save_as(tmp_path / "fresh")
    session.set_destination(str(tmp_path / "out"))
    ocd, mt = session.hub.ocd, session.hub.metatype
    # 4-6 types, then articles; standard records are provisioned by the backend, never by a user step
    session.add_type("T_Chair")
    added, _ = session.add_articles([pick(ocd, "MK", "DM", "CHAIR1"), pick(mt, "hmx", "layout", "MT_Desk")])
    for uid in added:
        if session.studio.project.articles[uid].source is SourceKind.OCD:
            session.assign("T_Chair", uid)
    design = session.studio.design
    assert design.type_interactors["T_Chair"], "standard interactors were not provisioned"
    standard_ia = next(i for i in design.type_interactors["T_Chair"] if de.record_lifecycle(design, "interactor", i) == "standard")
    page.refresh_all()

    # 7 Design shows all 22 real tables from the validated native engine run
    tab = page.design_tab
    report = session.validate()
    assert report.can_generate, [f.message for f in report.blocking]
    assert tab.live_table_selector.count() == 22 == len(TABLE_ORDER)
    shown = {}
    for stem in TABLE_ORDER:
        shown[stem] = live_rows(tab, stem)
        assert shown[stem] == [list(r) for r in report.tables.rows(stem)], stem
        assert tab.live_table.columnCount() == len(SCHEMAS[stem].columns)

    # 8 relationships + source trace
    rows = shown["article2type"]
    assert rows
    live_rows(tab, "article2type")
    tab.live_table.selectRow(0)
    tab._show_live_row_details()
    labels = {tab.live_row_details.item(i, 0).text(): tab.live_row_details.item(i, 1).text()
              for i in range(tab.live_row_details.rowCount())}
    assert "OCD article MK/DM/CHAIR1" in labels["Source trace"] and "T_Chair" in labels["Source trace"]
    live_rows(tab, "type")
    type_row = next(r for r in range(tab.live_table.rowCount()) if tab.live_table.item(r, 0).text().endswith("T_Chair"))
    tab.live_table.selectRow(type_row)
    tab._show_live_row_details()
    inter_col = [c.name for c in SCHEMAS["type"].columns].index("Interactors")
    assert tab.live_row_details.item(inter_col, 2).text()
    tab._open_live_relationship(inter_col, 2)                           # navigate to the related record
    assert tab.live_table_selector.currentData() == "interactor"
    assert tab.live_table.currentRow() >= 0

    # 9-11 supported edit: customised and protected; dependent live tables refresh
    action_id = design.interactors[standard_ia].actions[0]
    de.set_action_condition(design, action_id, "1 = 1")
    session.touch()
    assert de.record_lifecycle(design, "action", action_id) == "customized"
    before_actions = list(design.interactors[standard_ia].actions)
    session._provision_type_design(session.studio, "T_Chair")
    assert design.interactors[standard_ia].actions == before_actions
    assert design.actions[action_id].condition == "1 = 1"
    assert session.last_validation is None                              # edit invalidated the old result
    action_rows = live_rows(tab, "action")
    assert any("1 = 1" in " ".join(r) for r in action_rows)

    # 12-13 validation is of the very data Design shows
    report = session.validate()
    assert report.can_generate
    assert live_rows(tab, "action") == [list(r) for r in report.tables.rows("action")]

    # 14-16 generate; CSV equals the validated tables; all 22 tables + assets complete
    gen = session.generate()
    assert gen.success, gen.message
    pkg = Path(session.studio.settings.destination) / session.studio.package_name
    assert all((pkg / n).is_file() for n in EXPECTED_FILES)
    for stem in TABLE_ORDER:
        data = (pkg / SCHEMAS[stem].filename).read_bytes()
        assert data == report.tables.files[SCHEMAS[stem].filename], stem
    parsed = list(csv.reader(io.StringIO((pkg / SCHEMAS["action"].filename).read_text(encoding="utf-8")), delimiter=";"))
    assert len(parsed) >= len(report.tables.rows("action"))

    # 17-18 save, close, reopen: data, lifecycle and relationships survive
    session.save()
    reopened = StudioSession(session.hub)
    reopened.open(session.path)
    d2 = reopened.studio.design
    assert de.record_lifecycle(d2, "action", action_id) == "customized"
    assert de.record_lifecycle(d2, "interactor", standard_ia) == "standard"
    again = reopened.validate()
    assert again.can_generate
    for stem in TABLE_ORDER:
        assert again.tables.rows(stem) == report.tables.rows(stem), stem
    assert {(e.field, e.kind) for e in again.relationships.relationships} == \
           {(e.field, e.kind) for e in report.relationships.relationships}
