"""Phase E: the MK OAP Studio page, driven like a user (offscreen Qt). Dialogs are scripted; every control tested
here must change the project or the output. Background work runs inline (``tabs.SYNCHRONOUS``)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from models.oap_studio.model import SourceKind
from services.oap_studio.session import StudioSession
from tests.oap_studio.e2e_fixtures import make_session, write_png
from ui.oap_studio import assets_tab, common, design_tab, generation_tab, sources_tab, tabs, types_tab
from ui.pages.oap_studio_page import OapStudioPage

pytestmark = pytest.mark.usefixtures("qapp_offscreen")


@pytest.fixture(scope="module")
def qapp_offscreen():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def sync(monkeypatch):
    monkeypatch.setattr(tabs, "SYNCHRONOUS", True)


@pytest.fixture
def page(tmp_path, sync, monkeypatch):
    session = make_session(tmp_path)                 # synthetic OCD + Metatype sources already "connected"
    p = OapStudioPage(None, None, session)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    p._tmp = tmp_path
    yield p
    p.deleteLater()


def script(monkeypatch, *answers):
    """Replace ``ask`` everywhere it was imported by the next answers (``None`` = user cancels)."""
    queue = list(answers)

    def fake(title, fields, parent=None, validate=None, intro=""):
        assert queue, f"unexpected dialog: {title}"
        value = queue.pop(0)
        if value is not None:
            missing = [f.key for f in fields if f.required and not value.get(f.key)]
            assert not missing, f"{title}: required field(s) empty: {missing}"
        return value
    for module in (common, sources_tab, types_tab, design_tab, assets_tab, generation_tab):
        if hasattr(module, "ask"):
            monkeypatch.setattr(module, "ask", fake)
    return queue


def new_project(page, monkeypatch, name="UI Project", langs="en,de"):
    """A working project with the given name / languages (there is no Project tab to type them into)."""
    page.session.new_project(name, "mk", "demo", langs.split(","))
    page.session.dirty = True
    page.refresh_all()


def save(page, path):
    page._choose_save = lambda: str(path)
    page.save_project_as()


def select_rows(table, texts, column=3):
    table.clearSelection()
    sm = table.selectionModel()
    from PySide6.QtCore import QItemSelectionModel
    for r in range(table.rowCount()):
        if table.item(r, column).text() in texts:
            sm.select(table.model().index(r, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)


def test_design_exposes_live_native_oap_tables(page):
    design = page.design_tab
    assert design.sections.count() == 8
    assert design.live_table_selector.count() == 22
    assert design.live_table.objectName() == "liveOapTable"
    assert design.live_row_details.objectName() == "liveOapRowDetails"
    assert design.live_table_selector.currentData() == "action"
# ========================================================================================= project
def test_page_starts_with_an_empty_working_project_on_source_articles(page):
    assert page.header.status_pill is not None
    assert page.session.is_open and not page.session.dirty and page.session.path is None
    assert page.session.studio.project.name == "Untitled OAP project" and not page.session.studio.project.articles
    assert page.tabs.currentWidget() is page.sources_tab


def test_new_project_through_the_file_controller_replaces_the_work(page, monkeypatch):
    new_project(page, monkeypatch)
    page.session.add_type("T1")
    page._file_commands.prompt = lambda h: __import__("core.file_operations", fromlist=["x"]).UnsavedChoice.DISCARD
    page.new_project()
    p = page.session.studio.project
    assert p.name == "Untitled OAP project" and not p.types and not page.session.dirty
    assert page.tabs.currentWidget() is page.sources_tab


def test_save_as_open_and_dirty_prompt(page, monkeypatch, tmp_path):
    new_project(page, monkeypatch)
    save(page, tmp_path / "proj")
    assert page.session.path.name == "proj.oapstudio" and not page.session.dirty
    page.session.touch()
    asked = []
    from core.file_operations import UnsavedChoice
    page._file_commands.prompt = lambda h: asked.append(1) or UnsavedChoice.CANCEL
    page._choose_open = lambda: str(tmp_path / "proj.oapstudio")
    page.open_project()                                       # dirty -> asks, user declines -> nothing changes
    assert asked and page.session.dirty
    page._file_commands.prompt = lambda h: UnsavedChoice.DISCARD
    page.open_project()
    assert not page.session.dirty and page.session.studio.project.name == "UI Project"


def test_save_without_path_falls_back_to_save_as(page, monkeypatch, tmp_path):
    new_project(page, monkeypatch)
    page._choose_save = lambda: str(tmp_path / "viaSave")
    page.save_project()
    assert (tmp_path / "viaSave.oapstudio").is_file()


def test_back_button_asks_the_host_to_leave(page, monkeypatch):
    """The page only requests navigation; the Workbench resolves unsaved changes (tests/test_central_file_menu.py)."""
    new_project(page, monkeypatch)
    got = []
    page.back_requested.connect(lambda: got.append(1))
    page.back_button.click()
    assert got == [1]


# ========================================================================================= sources
def browse(page, kind, manufacturer, series):
    t = page.sources_tab
    t.kind.setCurrentIndex(t.kind.findData(kind))
    t._fill_filters()
    if manufacturer:
        index = t.manufacturer.findData(manufacturer)
        if index >= 0:
            t.manufacturer.setCurrentIndex(index)
    t._fill_series()
    index = t.series.findData(series)
    if index >= 0:
        t.series.setCurrentIndex(index)
    t.list_articles()


def include_articles(tab, identifiers):
    for row in range(tab.available.rowCount()):
        if tab.available.item(row, 1).text() in identifiers:
            tab.available.item(row, 0).setCheckState(Qt.CheckState.Checked)
    QApplication.processEvents()


def test_browse_filter_and_add_mixed_sources(page, monkeypatch):
    new_project(page, monkeypatch)
    tab = page.sources_tab
    browse(page, SourceKind.OCD, "MK", "DM")
    assert tab.available.rowCount() >= 4
    tab.search.setText("chair")
    assert [tab.available.item(row, 1).text() for row in range(tab.available.rowCount())] == ["CHAIR1"]
    include_articles(tab, {"CHAIR1"})
    tab.search.setText("")
    browse(page, SourceKind.METATYPE, "", "layout")
    include_articles(tab, {"MT_Desk"})
    assert sorted(article.source_id for article in page.session.studio.project.articles.values()) == [
        "CHAIR1", "MT_Desk"]
    assert page.session.studio.project.is_mixed


def test_adding_nothing_or_twice_is_handled(page, monkeypatch):
    new_project(page, monkeypatch)
    tab = page.sources_tab
    browse(page, SourceKind.OCD, "MK", "DM")
    assert not page.session.studio.project.articles
    include_articles(tab, {"CHAIR1"})
    include_articles(tab, {"CHAIR1"})
    assert len(page.session.studio.project.articles) == 1
    # Unchecking an included article removes it from the project.
    for row in range(tab.available.rowCount()):
        if tab.available.item(row, 1).text() == "CHAIR1":
            tab.available.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
    QApplication.processEvents()
    assert not page.session.studio.project.articles


def test_remove_articles_and_source_check(page, monkeypatch):
    new_project(page, monkeypatch)
    tab = page.sources_tab
    browse(page, SourceKind.OCD, "MK", "DM")
    include_articles(tab, {"CHAIR1", "STOOL1"})
    tab.check_sources()
    assert len(tab._status) == 2
    assert {article.source_id for article in page.session.studio.project.articles.values()} == {"CHAIR1", "STOOL1"}
    for row in range(tab.available.rowCount()):
        if tab.available.item(row, 1).text() == "STOOL1":
            tab.available.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
    QApplication.processEvents()
    assert [article.source_id for article in page.session.studio.project.articles.values()] == ["CHAIR1"]


def test_conflicting_identity_is_reported_by_project_validation(page, monkeypatch):
    new_project(page, monkeypatch)
    from models.oap_studio.model import OcdKey
    from services.oap_studio.validator import ProjectValidator
    project = page.session.studio.project
    project.add_article(OcdKey("MK", "DM", "CHAIR1"), "a")
    project.add_article(OcdKey("MK", "DM", "chair1"), "b")
    findings = ProjectValidator(project).validate().findings
    assert any(f.code == "OAP-KEY-CASE" for f in findings)


def test_connect_sources_reports_problems_without_crashing(page, monkeypatch):
    page.session.hub.clear()
    page.session.hub.config = None
    page.sources_tab.connect_sources()
    assert not page.session.hub.sources


def test_listing_without_connection_is_refused(page, monkeypatch):
    new_project(page, monkeypatch)
    page.session.hub.clear()
    page.sources_tab.list_articles()
    assert page.sources_tab.available.rowCount() == 0


# ========================================================================================= types
def seed_articles(page, monkeypatch):
    new_project(page, monkeypatch)
    t = page.sources_tab
    browse(page, SourceKind.OCD, "MK", "DM")
    include_articles(t, {"CHAIR1", "STOOL1"})
    browse(page, SourceKind.METATYPE, "", "layout")
    include_articles(t, {"MT_Desk"})


def test_type_lifecycle_and_assignments(page, monkeypatch):
    seed_articles(page, monkeypatch)
    t = page.types_tab
    script(monkeypatch, {"name": "T_One"}, {"name": "T_Two"})
    t.new_type()
    t.new_type()
    assert [x.name for x in page.session.studio.project.types] == ["OAP_Desk", "T_One", "T_Two"]
    script(monkeypatch, {"name": "T_Uno"})
    t._select("T_One")
    t.rename_type()
    assert t.current_type() == "T_Uno"

    uids = [a.uid for a in page.session.studio.project.articles.values()]

    class FakeDialog:
        def __init__(self, session, type_name, parent=None):
            self.type_name = type_name

        def exec(self):
            return QDialog.DialogCode.Accepted

        def chosen(self):
            from models.oap_studio.model import VarCodeType
            return uids[:2], VarCodeType.NONE, ""
    monkeypatch.setattr(types_tab, "AssignDialog", FakeDialog)
    t.assign()
    assert t.assignments.rowCount() == 2
    t._select("T_Two")
    t.assign()                                                # same articles in a second type
    others = {t.assignments.item(r, 6).text() for r in range(t.assignments.rowCount())}
    assert others == {"T_Uno"}                                # "also in types" shows the other assignment
    t.assignments.selectRow(0)
    t.unassign()
    assert t.assignments.rowCount() == 1
    t.delete_type()
    assert [x.name for x in page.session.studio.project.types] == ["OAP_Desk", "T_Uno"]


def test_oam_classes_are_stored_per_type(page, monkeypatch):
    new_project(page, monkeypatch)
    script(monkeypatch, {"name": "T"})
    page.types_tab.new_type()
    page.types_tab.oam.setPlainText("::a::B\n\n::c::D\n")
    page.types_tab.apply_oam()
    assert page.session.studio.project.types[0].oam_classes == ["::a::B", "::c::D"]


def test_assign_dialog_lists_project_articles_and_returns_choice(page, monkeypatch):
    seed_articles(page, monkeypatch)
    script(monkeypatch, {"name": "T"})
    page.types_tab.new_type()
    dialog = types_tab.AssignDialog(page.session, "T")
    dialog.list.selectAll()
    dialog.var.setCurrentIndex(dialog.var.findText("PVC"))
    dialog.variant.setText("AB*")
    uids, var, variant = dialog.chosen()
    assert len(uids) == 3 and var.value == "PVC" and variant == "AB*"


def test_ownership_conflict_resolution_and_alias_controls(page, monkeypatch):
    new_project(page, monkeypatch)
    from models.oap_studio.model import MetatypeKey, OcdKey
    p = page.session.studio.project
    o = p.add_article(OcdKey("MK", "DX", "TABLE1"), "t")
    m = p.add_article(MetatypeKey("hmx", "layout", "MT_T"), "m", covered_article_nrs={"TABLE1"})
    script(monkeypatch, {"cm": "MK", "cs": "DX", "om": "hmx", "os": "layout", "note": "same range"})
    page.types_tab.add_alias()
    assert len(p.aliases) == 1 and page.types_tab.aliases.rowCount() == 1
    t = page.types_tab
    assert t.overlaps.item(0, 0).text() == "CONFLICT"
    t.overlaps.selectRow(0)
    t.resolve(SourceKind.OCD)
    assert t.overlaps.item(0, 0).text() == "resolved" and t.overlaps.item(0, 3).text() == "ocd"
    t.aliases.selectRow(0)
    t.remove_alias()
    assert not p.aliases


# ========================================================================================= design
def seed_types(page, monkeypatch):
    seed_articles(page, monkeypatch)
    # The Metatype article has already provisioned OAP_Desk; rename that inferred type
    # instead of creating a duplicate type with the same suffix.
    script(monkeypatch, {"name": "T_Chair"})
    page.types_tab.new_type()
    page.session.rename_type("OAP_Desk", "T_Desk")
    p = page.session.studio.project
    by_id = {a.source_id: a.uid for a in p.articles.values()}
    page.session.assign("T_Chair", by_id["CHAIR1"])
    page.refresh_all()


def select_id(table, identifier):
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.text() == identifier:
            table.selectRow(row)
            return
    raise AssertionError(f"{identifier!r} not found in {table.objectName()}")


def select_first(table):
    table.selectRow(0)


def test_interactor_with_action_assignment_and_order(page, monkeypatch):
    seed_types(page, monkeypatch)
    page.session.studio.design.type_interactors["T_Chair"].clear()
    t = page.design_tab
    script(monkeypatch, {"name": "Edit", "symbol": "Edit", "size": "small", "action": "", "condition": ""})
    t.new_interactor()
    select_id(t.ia_table, "IA_Edit")
    script(monkeypatch, {"name": "SetBlue", "property": "Material", "value": "W", "object": "self", "condition": ""})
    t.new_action_for_interactor(__import__("models.oap_studio.design", fromlist=["ActionKind"]).ActionKind.PROP_CHANGE)
    assert t.ia_actions.item(0, 0).text() == "AC_PC_SetBlue"
    script(monkeypatch, {"type": "T_Chair"})
    t.assign_to_type()
    script(monkeypatch, {"name": "Second", "symbol": "Add", "size": "large", "action": "AC_PC_SetBlue", "condition": ""})
    t.new_interactor()
    select_id(t.ia_table, "IA_Second")
    script(monkeypatch, {"type": "T_Chair"})
    t.assign_to_type()
    assert page.session.studio.design.type_interactors["T_Chair"] == ["IA_Edit", "IA_Second"]
    t.ia_types.selectRow(0)
    t.move_in_type(-1)
    assert page.session.studio.design.type_interactors["T_Chair"] == ["IA_Second", "IA_Edit"]
    t.unassign_from_type()
    assert page.session.studio.design.type_interactors["T_Chair"] == ["IA_Edit"]


def test_interactor_condition_position_and_3d(page, monkeypatch):
    seed_types(page, monkeypatch)
    t = page.design_tab
    script(monkeypatch, {"name": "I", "symbol": "Edit", "size": "small", "action": "", "condition": ""})
    t.new_interactor()
    select_id(t.ia_table, "IA_I")
    script(monkeypatch, {"condition": "GWidth > 100"})
    t.set_ia_condition()
    script(monkeypatch, {"mode": "Tripel", "x": "0.1", "y": "1", "z": "2", "expr": ""})
    t.set_position()
    script(monkeypatch, {"direction": "FrontView", "angle": "120"})
    t.set_3d()
    ia = page.session.studio.design.interactors["IA_I"]
    d = page.session.studio.design
    assert ia.condition == "GWidth > 100"
    assert (d.numtripels[ia.symbol_displays[0].offset].x, d.numtripels[ia.symbol_displays[0].offset].z) == ("0.1", "2")
    assert ia.symbol_displays[0].view_angle == "120" and ia.symbol_displays[0].direction
    script(monkeypatch, {"mode": "Expr", "x": "", "y": "", "z": "", "expr": "GWidth / 2"})
    t.set_position()
    assert ia.symbol_displays[0].offset_type == "Expr"


def test_every_action_kind_can_be_created_from_the_menu(page, monkeypatch):
    from models.oap_studio.design import ActionKind
    from services.oap_studio import design_actions as da
    seed_types(page, monkeypatch)
    t = page.design_tab
    answers = {
        ActionKind.NO_ACTION: {"name": "A0", "condition": ""},
        ActionKind.PROP_CHANGE: {"name": "A1", "property": "P", "value": "v", "object": "self", "condition": ""},
        ActionKind.PROP_EDIT: {"name": "A2", "title": "Ttl", "props": "P1\nP2", "classes": "", "state": "None",
                               "object": "self", "condition": ""},
        ActionKind.CREATE_OBJ: {"name": "A3", "parent": "parent", "mode": "Explicit", "package": "::p", "article": "X",
                                "var_code": "", "arg1": "", "arg2": "", "arg3": "", "condition": ""},
        ActionKind.SHOW_MEDIA: {"name": "A4", "media_type": "YouTube", "media": "abc", "language": "", "condition": ""},
        ActionKind.ACTION_CHOICE: {"name": "A5", "title": "Pick", "view_type": "", "condition": ""},
        ActionKind.METHOD_CALL: {"context": "::m::s::C", "method": "go", "arguments": "1", "call_type": "Instance",
                                 "object": "self", "basename": ""},
        ActionKind.MESSAGE: {"name": "A7", "arg_type": "Text", "text": "hello", "method": "", "condition": ""},
        ActionKind.DIM_CHANGE: {"name": "A8", "dimension": "X", "property": "W", "multiplier": "0.001",
                                "precision": "0.001", "condition": ""},
        ActionKind.DELETE_OBJ: {"name": "A9", "object": "self", "condition": ""},
        ActionKind.SELECT_OBJ: {"name": "A10", "object": "parent", "condition": ""},
    }
    assert set(answers) == set(da.ACTION_KIND_LABELS)
    for kind, values in answers.items():
        script(monkeypatch, values)
        t.new_standalone_action(kind)
    assert {a.kind for a in page.session.studio.design.actions.values()} == set(ActionKind)
    assert t.action_table.rowCount() == len(page.session.studio.design.actions)


def test_cancelled_and_invalid_action_dialogs_change_nothing(page, monkeypatch):
    from models.oap_studio.design import ActionKind
    seed_types(page, monkeypatch)
    t = page.design_tab
    actions_before = set(page.session.studio.design.actions)
    script(monkeypatch, None)
    t.new_standalone_action(ActionKind.NO_ACTION)
    script(monkeypatch, {"name": "bad name", "condition": ""})          # illegal character -> message, nothing created
    t.new_standalone_action(ActionKind.NO_ACTION)
    assert set(page.session.studio.design.actions) == actions_before


def test_delete_action_is_guarded_by_references(page, monkeypatch):
    from models.oap_studio.design import ActionKind
    seed_types(page, monkeypatch)
    t = page.design_tab
    script(monkeypatch, {"name": "I", "symbol": "Add", "size": "small", "action": "", "condition": ""})
    t.new_interactor()
    select_id(t.ia_table, "IA_I")
    script(monkeypatch, {"name": "N", "condition": ""})
    t.new_action_for_interactor(ActionKind.NO_ACTION)
    select_id(t.action_table, "AC_NA_N")
    t.delete_action()                                                    # used by IA_I -> refused
    assert "AC_NA_N" in page.session.studio.design.actions
    select_id(t.ia_actions, "AC_NA_N")
    t.remove_interactor_action()
    select_id(t.action_table, "AC_NA_N")
    t.delete_action()
    assert "AC_NA_N" not in page.session.studio.design.actions


def test_action_condition_edit(page, monkeypatch):
    from models.oap_studio.design import ActionKind
    seed_types(page, monkeypatch)
    t = page.design_tab
    script(monkeypatch, {"name": "N", "condition": ""})
    t.new_standalone_action(ActionKind.NO_ACTION)
    select_id(t.action_table, "AC_NA_N")
    script(monkeypatch, {"condition": "GColor == 'Red'"})
    t.set_action_condition()
    assert page.session.studio.design.actions["AC_NA_N"].condition == "GColor == 'Red'"


def test_choice_list_items(page, monkeypatch):
    from models.oap_studio.design import ActionKind
    seed_types(page, monkeypatch)
    t = page.design_tab
    script(monkeypatch, {"name": "Pick", "title": "Pick_one", "view_type": "", "condition": ""})
    t.new_standalone_action(ActionKind.ACTION_CHOICE)
    select_id(t.choice_table, "ACH_Pick")
    script(monkeypatch, {"action": "", "name": "OptA", "text": "Option_A", "image": "", "condition": ""})
    t.add_choice_item()
    script(monkeypatch, {"action": "", "name": "", "text": "", "image": "", "condition": ""})
    t.add_choice_item()                                                  # neither action nor name -> refused
    assert t.item_table.rowCount() == 1 and t.item_table.item(0, 1).text() == "AC_NA_OptA"
    t.item_table.selectRow(0)
    t.remove_choice_item()
    assert t.item_table.rowCount() == 0


def test_texts_are_editable_per_language(page, monkeypatch):
    seed_types(page, monkeypatch)
    t = page.design_tab
    script(monkeypatch, {"name": "greet"})
    t.new_text()
    assert t.text_table.columnCount() == 3 and t.text_table.horizontalHeaderItem(2).text() == "de"
    t.text_table.item(0, 1).setText("Hello")
    t.text_table.item(0, 2).setText("Hallo Über")
    assert page.session.studio.design.texts["TXT_greet"] == {"en": "Hello", "de": "Hallo Über"}
    t.text_table.item(0, 2).setText("")
    assert "de" not in page.session.studio.design.texts["TXT_greet"]
    t.text_table.selectRow(0)
    t.delete_text()
    assert "TXT_greet" not in page.session.studio.design.texts


def test_image_sets_and_objects(page, monkeypatch):
    seed_types(page, monkeypatch)
    t = page.design_tab
    script(monkeypatch, {"name": "pic", "size": "tile_small", "width": "", "height": "", "languages": "en"})
    t.new_image_set()
    assert t.image_table.item(0, 0).text() == "IMG_pic" and t.image_table.item(0, 2).text() == "en"
    script(monkeypatch, {"name": "obj", "context": "::m::s::C", "method": "get", "arguments": "", "call_type": "Instance",
                         "object": "self", "basename": ""})
    t.new_object()
    assert "OB_obj" in page.session.studio.design.objects
    names = [t.object_table.item(r, 0).text() for r in range(t.object_table.rowCount())]
    assert names[:3] == ["OB_self", "OB_parent", "OB_top"] or set(names[:3]) == {"OB_self", "OB_parent", "OB_top"}
    t.object_table.selectRow(names.index("OB_obj"))
    t.delete_object()
    assert "OB_obj" not in page.session.studio.design.objects
    t.image_table.selectRow(0)
    t.delete_image_set()
    assert not page.session.studio.design.images


# ========================================================================================= assets
def image_project(page, monkeypatch, tmp_path):
    seed_types(page, monkeypatch)
    save(page, tmp_path / "img")
    t = page.design_tab
    script(monkeypatch, {"name": "pic", "size": "tile_small", "width": "", "height": "", "languages": ""})
    t.new_image_set()
    d = page.session.studio.design
    ia, choice = d.add_choicelist_interactor("Pick", "Pick")
    d.add_choice_item(choice, d.add_no_action("Opt"), "Opt", "IMG_pic")
    d.assign_interactor("T_Chair", ia)
    page.session.touch()
    page.refresh_all()


def test_assets_tab_lists_missing_slots_and_imports(page, monkeypatch, tmp_path):
    image_project(page, monkeypatch, tmp_path)
    a = page.assets_tab
    assert a.table.rowCount() == 2 and {a.table.item(r, 4).text() for r in range(2)} == {"MISSING"}
    write_png(tmp_path / "one.png", 50, 50)
    write_png(tmp_path / "two.png", 100, 100)
    a.table.selectRow(0)
    a._chooser = lambda title: str(tmp_path / "one.png")
    a.import_selected(False)
    a.table.selectRow(1)
    a._chooser = lambda title: str(tmp_path / "two.png")
    a.import_selected(False)
    assert {a.table.item(r, 4).text() for r in range(2)} == {"OK"} and "2 of 2" in a.summary.text()
    a.table.selectRow(0)
    a.remove_selected()
    assert a.table.item(0, 4).text() == "MISSING"


def test_assets_tab_rejects_a_bad_image_with_the_reason(page, monkeypatch, tmp_path):
    image_project(page, monkeypatch, tmp_path)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: messages.append(text))
    write_png(tmp_path / "bad.png", 20, 20)
    a = page.assets_tab
    a.table.selectRow(0)
    a._chooser = lambda title: str(tmp_path / "bad.png")
    a.import_selected(False)
    assert messages and "expected 50x50" in messages[-1] and a.table.item(0, 4).text() == "MISSING"


def test_assets_tab_convert_and_all_dprs(page, monkeypatch, tmp_path):
    PIL = pytest.importorskip("PIL.Image")
    image_project(page, monkeypatch, tmp_path)
    src = tmp_path / "big.jpg"
    PIL.new("RGB", (400, 400), (0, 120, 0)).save(src)
    a = page.assets_tab
    a.table.selectRow(0)
    a._chooser = lambda title: str(src)
    a.import_all_dprs()
    assert {a.table.item(r, 4).text() for r in range(2)} == {"OK"}


def test_assets_without_saved_project_say_so(page, monkeypatch, tmp_path):
    seed_types(page, monkeypatch)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: messages.append(text))
    page.session.studio.design.add_image_set("p", __import__("models.oap_studio.design", fromlist=["ImageSize"]).ImageSize("tile_small"))
    page.assets_tab.refresh()
    write_png(tmp_path / "x.png", 50, 50)
    page.assets_tab.table.selectRow(0)
    page.assets_tab._chooser = lambda title: str(tmp_path / "x.png")
    page.assets_tab.import_selected(False)
    assert messages and "Save the project first" in messages[-1]


# ========================================================================================= validation
def complete_project(page, monkeypatch, tmp_path):
    seed_types(page, monkeypatch)
    save(page, tmp_path / "full")
    d = page.session.studio.design
    ia = d.add_interactor("Nothing", __import__("models.oap_studio.design", fromlist=["SymbolType"]).SymbolType.MATERIAL,
                          __import__("models.oap_studio.design", fromlist=["SymbolSize"]).SymbolSize.SMALL,
                          [d.add_no_action("DoNothing")])
    d.assign_interactor("T_Chair", ia)
    d.assign_interactor("T_Desk", ia)
    page.session.touch()
    page.refresh_all()


def test_live_design_table_uses_validated_output_and_resolves_type_interactors(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    report = page.session.validate()
    assert report.tables is not None
    t = page.design_tab
    t.live_table_selector.setCurrentIndex(t.live_table_selector.findData("type"))
    t._fill_live_table()
    assert t.live_table.rowCount() == len(report.tables.rows("type"))
    assert t.live_table.rowCount() > 0

    # Select a type row and verify the interactor IDs resolve to actual generated rows.
    for row in range(t.live_table.rowCount()):
        if t.live_table.item(row, 0).text() == "OAP_T_Chair":
            t.live_table.selectRow(row)
            break
    else:
        pytest.fail("OAP_T_Chair is missing from generated oap_type.csv")
    t._show_live_row_details()
    relationship_column = 2
    resolved = [t.live_row_details.item(i, relationship_column).text()
                for i in range(t.live_row_details.rowCount())]
    assert any("oap_interactor.csv" in value for value in resolved)

def test_validation_groups_by_severity_and_filters(page, monkeypatch, tmp_path):
    new_project(page, monkeypatch)
    v = page.validation_tab
    v.run_button.click()
    titles = [v.tree.topLevelItem(i).text(0) for i in range(v.tree.topLevelItemCount())]
    assert titles[0].startswith("Errors") and "BLOCKED" in v.summary.text()
    codes = [v.tree.topLevelItem(0).child(i).text(0) for i in range(v.tree.topLevelItem(0).childCount())]
    assert "OAP-PROJECT-NOTYPE" in codes
    v.filter.setText("NOTYPE")
    assert v.tree.topLevelItem(0).childCount() == 1 and v.tree.topLevelItemCount() == 1
    assert "error" in page.header.status_pill.text().lower() or "Error" in page.header.status_pill.text()


def test_validation_clean_project_shows_ready(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    page.validation_tab.run_button.click()
    assert page.validation_tab.summary.text().startswith("Ready")
    assert "Pre-generation status: ready" in page.generation_tab.pre_status.text()


def test_double_click_navigates_to_the_affected_item(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    d = page.session.studio.design
    d.add_text("only_en", {"en": "x"})
    page.session.touch()
    v = page.validation_tab
    v.run_button.click()

    def find(code):
        for g in range(v.tree.topLevelItemCount()):
            grp = v.tree.topLevelItem(g)
            for i in range(grp.childCount()):
                if grp.child(i).text(0) == code:
                    return grp.child(i)
    item = find("OAP-TEXT-PLACEHOLDER")
    v.tree.itemDoubleClicked.emit(item, 0)
    assert page.tabs.currentWidget() is page.design_tab
    assert page.design_tab.sections.currentIndex() == 3 and page.design_tab.text_table.currentRow() == 0

    page.session.studio.project.add_type("Empty")
    page.session.touch()
    v.run_button.click()
    v.tree.itemDoubleClicked.emit(find("OAP-TYPE-EMPTY"), 0)
    assert page.tabs.currentWidget() is page.types_tab and page.types_tab.current_type() == "Empty"


def test_validation_navigation_to_missing_image_opens_assets(page, monkeypatch, tmp_path):
    image_project(page, monkeypatch, tmp_path)
    v = page.validation_tab
    v.run_button.click()
    item = next(v.tree.topLevelItem(0).child(i) for i in range(v.tree.topLevelItem(0).childCount())
                if v.tree.topLevelItem(0).child(i).text(0) == "OAP-ASSET-MISSING")
    v.tree.itemDoubleClicked.emit(item, 0)
    assert page.tabs.currentWidget() is page.assets_tab and page.assets_tab.table.currentRow() >= 0


def test_editing_invalidates_the_last_validation(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    page.validation_tab.run_button.click()
    assert page.session.last_validation is not None
    script(monkeypatch, {"name": "late"})
    page.design_tab.new_text()
    assert page.session.last_validation is None and "not validated" in page.validation_tab.summary.text().lower()


# ========================================================================================= generation
def test_generate_from_the_page_writes_the_package_and_shows_files(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    g = page.generation_tab
    g.destination.setText(str(tmp_path / "out"))
    g.package.setText("PackageA")
    g._store_settings()
    assert g.target_label.text().endswith("PackageA")
    g.generate_button.click()
    assert "SUCCESS" in g.result.text() and g.progress.value() == 100
    assert (tmp_path / "out" / "PackageA" / "oap_type.csv").is_file()
    names = [g.files.item(r, 0).text() for r in range(g.files.rowCount())]
    assert "oap_article2type.csv" in names and "oap.inp_descr" in names
    assert "SUCCESS" in g.report.toPlainText() and "ARTICLES" in g.report.toPlainText()


def test_generation_blocked_shows_reason_and_writes_nothing(page, monkeypatch, tmp_path):
    new_project(page, monkeypatch)
    g = page.generation_tab
    g.destination.setText(str(tmp_path / "out"))
    g._store_settings()
    g.generate_button.click()
    assert "FAILED (validation)" in g.result.text() and not (tmp_path / "out" / "UI_Project").exists()
    assert "OAP-PROJECT-NOTYPE" in g.report.toPlainText()


def test_generation_requires_a_destination(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: messages.append(text))
    page.generation_tab.generate_button.click()
    assert messages and "destination" in messages[-1].lower()


def test_existing_package_asks_and_honours_the_answer(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    g = page.generation_tab
    g.destination.setText(str(tmp_path / "out"))
    g._store_settings()
    g.generate_button.click()
    pkg = tmp_path / "out" / "UI_Project"
    (pkg / "marker.txt").write_text("old", encoding="utf-8")
    asked = []
    g._confirm_overwrite = lambda target: asked.append(target) or False
    g.generate_button.click()
    assert asked and (pkg / "marker.txt").exists() and "FAILED (destination)" in g.result.text()
    g._confirm_overwrite = lambda target: True
    g.generate_button.click()
    assert not (pkg / "marker.txt").exists() and "SUCCESS" in g.result.text()


def test_open_folder_needs_a_generated_package(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: messages.append(text))
    # The action is correctly disabled until a package exists; exercise the
    # guarded handler directly to verify its warning path.
    assert not page.generation_tab.open_button.isEnabled()
    page.generation_tab.open_folder()
    assert messages and "no generated package" in messages[-1]
    opened = []
    monkeypatch.setattr(generation_tab.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    page.generation_tab.destination.setText(str(tmp_path / "out"))
    page.generation_tab._store_settings()
    page.generation_tab.generate_button.click()
    page.generation_tab.open_button.click()
    assert opened and opened[0].endswith("UI_Project")


# ========================================================================================= integration in the main window
def test_main_window_opens_the_studio_page_and_returns(tmp_path, sync, monkeypatch):
    from core.modules import WorkbenchModule
    from ui.main_window import MainWindow
    window = MainWindow()
    try:
        window._on_module_selected(WorkbenchModule.OAP_STUDIO)
        page = window._oap_studio_page
        assert isinstance(page, OapStudioPage) and window._stack.currentWidget() is page
        assert page.tabs.count() == 6 and [page.tabs.tabText(i) for i in range(6)][0] == "1 Source articles"
        page.back_button.click()
        assert window._active_module is None and not page.isVisible()
        window._on_module_selected(WorkbenchModule.OAP_STUDIO)
        assert window._oap_studio_page is page                           # built once
    finally:
        window.close()


def test_no_button_is_disconnected(page):
    """Audit: every push button on every tab (and the header) has at least one slot on ``clicked``."""
    from PySide6.QtCore import QMetaMethod
    from PySide6.QtWidgets import QPushButton
    orphans = []
    for index in range(page.tabs.count()):
        page.tabs.setCurrentIndex(index)
        for b in page.tabs.widget(index).findChildren(QPushButton):
            if b.receivers("2clicked(bool)") == 0 and b.text() and b.menu() is None:
                orphans.append((page.tabs.tabText(index), b.text()))
    for b in page.findChildren(QPushButton):
        if b.text() and b.menu() is None and b.receivers("2clicked(bool)") == 0:
            orphans.append(("page", b.text()))
    assert not orphans, orphans
    assert page.tabs.count() == 6


def test_design_source_record_inventory_tracks_live_model_relationships(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    tab = page.design_tab
    index = tab.section_names.index("Source record inventory")
    tab.select_subsection(index)
    tab._fill_source_records()

    rows = [
        tuple(tab.source_record_table.item(row, col).text()
              for col in range(tab.source_record_table.columnCount()))
        for row in range(tab.source_record_table.rowCount())
    ]
    assert any(row[0] == "type" and row[1] == "T_Chair" for row in rows)
    assert any(row[0] == "interactor" and row[3] == "T_Chair, T_Desk" for row in rows)
    assert any(row[0] == "action" and "[interactor]" in row[4] for row in rows)


def test_source_record_inventory_opens_existing_editor_on_double_click(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    tab = page.design_tab
    tab._fill_source_records()
    row = next(i for i in range(tab.source_record_table.rowCount())
               if tab.source_record_table.item(i, 0).text() == "interactor"
               and tab.source_record_table.item(i, 1).text() == "IA_Nothing")
    tab._open_source_record(row, 1)
    assert tab.sections.currentIndex() == tab.section_names.index("Interactors")
    assert tab.ia_table.currentRow() >= 0
    selected = tab.ia_table.item(tab.ia_table.currentRow(), 0)
    assert selected.data(__import__("PySide6.QtCore", fromlist=["Qt"]).Qt.ItemDataRole.UserRole) == "IA_Nothing"

def test_source_inventory_parameter_record_opens_owning_action_editor(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    tab = page.design_tab
    page.session.validate()
    tab._fill_live_table()
    tab._fill_source_records()
    action = next(a for a in page.session.studio.design.actions.values()
                  if a.kind.value == "CreateObj")
    row = next(i for i in range(tab.source_record_table.rowCount())
               if tab.source_record_table.item(i, 0).text() == "createobj"
               and tab.source_record_table.item(i, 1).text() == action.parameter)
    tab._open_source_record(row, 1)
    assert tab.sections.currentIndex() == tab.section_names.index("Actions")
    selected = tab.action_table.item(tab.action_table.currentRow(), 0)
    assert selected.data(Qt.ItemDataRole.UserRole) == action.id

def test_live_oap_row_opens_its_canonical_source_editor(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    tab = page.design_tab
    page.session.validate()
    tab._fill_live_table()
    tab._fill_source_records()
    action = next(a for a in page.session.studio.design.actions.values()
                  if a.kind.value == "CreateObj")
    tab.live_table_selector.setCurrentIndex(tab.live_table_selector.findData("createobj"))
    generated_row = next(
        row for row in range(tab.live_table.rowCount())
        if tab.live_table.item(row, 0).text() == action.parameter
    )
    tab._open_live_row_source(generated_row, 0)
    assert tab.sections.currentIndex() == tab.section_names.index("Actions")
    selected = tab.action_table.item(tab.action_table.currentRow(), 0)
    assert selected.data(Qt.ItemDataRole.UserRole) == action.id

def test_existing_interactor_can_be_edited_without_changing_its_identity(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    tab = page.design_tab
    tab._fill_interactors()
    row = next(i for i in range(tab.ia_table.rowCount())
               if tab.ia_table.item(i, 0).data(Qt.ItemDataRole.UserRole) == "IA_Nothing")
    tab.ia_table.selectRow(row)
    ia = tab.current_interactor()
    old_id = ia.id
    script(monkeypatch, {"symbol": "Attention", "size": "large", "condition": "true"})
    tab.edit_interactor()
    assert ia.id == old_id
    assert ia.symbol_type.value == "Attention"
    assert ia.symbol_size.value == "large"
    assert ia.condition == "true"
    assert page.session.dirty


def test_existing_action_condition_can_be_edited_and_invalidates_preview(page, monkeypatch, tmp_path):
    complete_project(page, monkeypatch, tmp_path)
    tab = page.design_tab
    action = next(iter(page.session.studio.design.actions.values()))
    tab._fill_actions()
    row = next(i for i in range(tab.action_table.rowCount())
               if tab.action_table.item(i, 0).data(Qt.ItemDataRole.UserRole) == action.id)
    tab.action_table.selectRow(row)
    script(monkeypatch, {"condition": "true"})
    tab.edit_action_condition()
    assert action.condition == "true"
    assert page.session.dirty
    assert page.session.last_validation is None

