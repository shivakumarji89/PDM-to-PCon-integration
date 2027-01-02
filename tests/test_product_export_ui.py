"""Product page integration and the preview / approval dialog (offscreen, no MDB)."""
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from core.application_context import ApplicationContext
from core.modules import WorkbenchModule
from models.product import Product
from models.snapshot import Snapshot
from services.product_mdb_export_service import ProductIdentity, ProductPlan, T_GRP, T_OFML, T_PKG
from ui.dialogs.product_export_dialog import ProductExportDialog
from ui.pages.product_page import ProductPage

_app = QApplication.instance() or QApplication([])
IDENT = ProductIdentity("hmx", "RATIODESKS", "ratiodesks", "RATIODESKS", "Ratio Desks")


def _plan():
    plan = ProductPlan(identity=IDENT, mdb_path="x.mdb")
    plan.status = {T_GRP: "different", T_PKG: "different", T_OFML: "missing"}
    plan.differences = [
        {"table": T_GRP, "key": "RATIODESKS", "field": "com_ComGroupLabel", "existing": "Old",
         "incoming": "RATIODESKS", "where": {"com_ComGroupID": 60}},
        {"table": T_PKG, "key": "ratiodesks", "field": "reg_ProgramLabel", "existing": None,
         "incoming": "Ratio Desks", "where": {"com_PackageID": 246}}]
    plan.supporting = [{"table": T_OFML, "package_id": 246, "rows": [
        {"com_OfmlTypeID": 516, "com_PackageID": 246, "com_OfmlTypeLabel": "ANY", "com_OfmlTypeMF": "ofml",
         "com_OfmlTypePK": "xoi", "com_OfmlTypeName": "xOiAnyArticle"}]}]
    plan.mdb_only = {T_GRP: 54, T_PKG: 2}
    return plan


def test_dialog_never_preapproves_and_approves_fields_independently():
    dlg = ProductExportDialog(_plan())
    assert dlg.approved_differences() == set() and not dlg.approve_supporting()
    assert not dlg._export_btn.isEnabled() and dlg._export_btn.text() == "Nothing to export"
    first, key = dlg._diff_items[0]
    first.setCheckState(0, Qt.CheckState.Checked)
    assert dlg.approved_differences() == {key}
    assert dlg._export_btn.isEnabled()
    titles = [dlg._tree.topLevelItem(i).text(0) for i in range(dlg._tree.topLevelItemCount())]
    assert any(t.startswith("MDB-only") and t.endswith("(56)") for t in titles)
    child = dlg._diff_items[1][0]
    assert [child.text(c) for c in (0, 2, 3)] == ["reg_ProgramLabel", "(empty)", "Ratio Desks"]
    dlg.tick_all_supporting(True)
    assert dlg.approve_supporting()


def _page():
    with patch.object(ProductPage, "_load_navigator", lambda *a, **k: None):
        page = ProductPage(ApplicationContext())
    page.set_module(WorkbenchModule.MAINTENANCE)
    return page


def test_full_working_copy_export_routes_through_combined_incremental_scope():
    from ui.main_window import MainWindow

    calls = []
    window = SimpleNamespace(
        _context=SimpleNamespace(mdb_working_snapshot=object()),
        _on_export_working_copy_incremental=lambda scopes, selected_article_ids=None:
            calls.append((scopes, selected_article_ids)),
    )

    MainWindow._export_full_working_copy(window, {"A1", "A2"})

    assert calls == [(["full"], {"A1", "A2"})]


def test_panel_shows_distinct_line_and_program_labels():
    page = _page()
    product = Product(code="RD1", name="Desk", range_name="Ratio Desks", series_id="7")
    page._context.register_pdm_snapshot(Snapshot(product=product))
    with patch.object(ApplicationContext, "mdb_export_session_service", MagicMock(get_active=lambda s: None)):
        page._refresh_export_metadata(product)
    # Product line and program codes are retained as canonical defaults for
    # export editing; the current panel displays the program label only.
    assert page._identity_defaults["product_line"] == "RATIODESKS"
    assert page._identity_defaults["program"] == "ratiodesks"
    assert page._identity_defaults["program_label"] == "Ratio Desks"
    assert page._info_program_label.text() == "Ratio Desks"
    page._reset_display()
    assert page._info_program_label.text() == "-"


class _SyncRunner:
    busy = False

    def begin(self, title, popup=True):
        return True

    def end(self):
        pass

    def run(self, work, *, finished, failed, total_steps=1):
        try:
            result = work(lambda *_: None)
        except Exception as exc:
            failed(str(exc))
            return
        finished(result)


def test_export_button_delegates_lifecycle_to_workflow_coordinator(monkeypatch):
    page = _page()
    product = Product(code="RD1", name="Desk", range_name="Ratio Desks", series_id="7")
    working = Snapshot(product=product)
    page._context._mdb_working_snapshot = working
    page._repository_link_product = lambda: product
    page._product_export_runner = _SyncRunner()
    calls = []

    class FakeCoordinator:
        def __init__(self, _ctx):
            pass

        def begin_product_export(self, snapshot, sessions, repo):
            calls.append(("begin", snapshot))
            return {"target": {"kind": "existing"}, "identity": IDENT}

        def prepare_product_export(self, snapshot, sessions, state, folder=None):
            calls.append(("prepare", folder))
            return {"prepared": {"mdb_path": "t.mdb", "created": False},
                    "plan": _plan(), "state": state}

        def execute_product_export(self, snapshot, sessions, prepared_state,
                                   approved_differences=None, approve_supporting=False):
            calls.append(("execute", set(approved_differences), approve_supporting))
            return {
                "outcome": {"ok": True, "inserted": 0, "fields_updated": 1,
                            "pending_overwrite": 1, "supporting_pending": 1},
                "session": SimpleNamespace(package_id=246, comgroup_id=60, program_code="ratiodesks"),
                "bind_error": None,
            }

    class AutoDialog:
        class DialogCode:
            Accepted = 1

        def __init__(self, plan, parent=None, target=""):
            pass

        def exec(self):
            return 1

        def approved_differences(self):
            return {(T_GRP, "RATIODESKS", "com_ComGroupLabel")}

        def approve_supporting(self):
            return False

    monkeypatch.setattr("services.working_copy_identity.is_template_copy", lambda _snapshot: True)
    monkeypatch.setattr("services.workflow_mdb_export_service.WorkflowMdbExportService", FakeCoordinator)
    monkeypatch.setattr("ui.dialogs.product_export_dialog.ProductExportDialog", AutoDialog)
    info = MagicMock()
    monkeypatch.setattr(QMessageBox, "information", info)
    with patch.object(ApplicationContext, "mdb_export_session_service", MagicMock(get_active=lambda s: None)):
        page._on_export_product_to_mdb()
    assert calls == [
        ("begin", working), ("prepare", None),
        ("execute", {(T_GRP, "RATIODESKS", "com_ComGroupLabel")}, False),
    ]
    assert info.called and "package 246" in info.call_args[0][2]



def test_build_full_mdb_uses_seven_stage_coordinator(monkeypatch):
    # These tests cover the legacy seven-stage Product workflow (OAP), not ProductStudio's
    # combined incremental working-copy export path.
    page_module = WorkbenchModule.OAP
    page = _page()
    page._context_module = page_module
    product = Product(code="RD1", name="Desk", range_name="Ratio Desks", series_id="7")
    snapshot = Snapshot(product=product)
    snapshot.workflow_state = {"articles": {"export_selected_article_ids": ["A1", "A2"]}}
    page._context.register_pdm_snapshot(snapshot)
    page._repository_link_product = lambda: product
    page._product_export_runner = _SyncRunner()
    session = SimpleNamespace(mdb_path="target.mdb", manufacturer_id="hmx", material_mf="hmx", material_pk="basics", program_code="ratiodesks", package_id=246, comgroup_id=60)
    calls = []

    class FakeCoordinator:
        def __init__(self, _ctx):
            pass

        def prepare_full_build_class_creation(self, got_snapshot, got_session):
            return {"ok": True}

        def export_full_mdb(self, got_snapshot, got_session, selected, progress_callback=None):
            calls.append((got_snapshot, got_session, selected))
            return {
                "ok": True, "complete": True, "mdb_path": "target.mdb",
                "stages": [{"workflow": name, "ok": True, "result": {}}
                           for name in ("product", "articles", "class_creation",
                                        "properties_values", "text", "relations", "pricing")],
            }

    monkeypatch.setattr(
        "services.workflow_mdb_export_service.WorkflowMdbExportService", FakeCoordinator)
    monkeypatch.setattr(
        "ui.dialogs.workspace_type_dialog.ensure_workspace_type_known", lambda *a: True)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    info = MagicMock()
    monkeypatch.setattr(QMessageBox, "information", info)
    with patch.object(
        ApplicationContext, "mdb_export_session_service",
        MagicMock(get_active=lambda snap: session),
    ):
        page._on_build_full_mdb()

    assert calls == [(snapshot, session, {"A1", "A2"})]
    assert info.called and "Full MDB build completed" in info.call_args[0][2]



def test_build_full_mdb_attaches_selected_existing_mdb_when_session_missing(monkeypatch):
    # These tests cover the legacy seven-stage Product workflow (OAP), not ProductStudio's
    # combined incremental working-copy export path.
    page_module = WorkbenchModule.OAP
    page = _page()
    page._context_module = page_module
    product = Product(code="RD1", name="Desk", range_name="Ratio Desks", series_id="7")
    snapshot = Snapshot(product=product)
    snapshot.workflow_state = {"articles": {"export_selected_article_ids": ["A1"]}}
    page._context.register_pdm_snapshot(snapshot)
    page._repository_link_product = lambda: product
    page._product_export_runner = _SyncRunner()
    session = SimpleNamespace(
        mdb_path="target.mdb", manufacturer_id="hmx", material_mf="hmx",
        material_pk="basics", program_code="ratiodesks", package_id=246, comgroup_id=60,
    )
    calls = []

    class FakeExporter:
        def bind_session(self, sessions, got_snapshot, mdb_path, identity,
                         template_kind="", rebind=False):
            calls.append(("bind", mdb_path, template_kind, rebind))
            return session

    class FakeCoordinator:
        def __init__(self, _ctx):
            pass

        def prepare_full_build_class_creation(self, got_snapshot, got_session):
            return {"ok": True}

        def begin_product_export(self, got_snapshot, sessions, repository):
            calls.append(("begin", repository))
            return {
                "target": {"kind": "existing", "mdb_path": "target.mdb",
                           "template_kind": "Ratio", "rebind": False},
                "identity": IDENT, "exporter": FakeExporter(),
            }

        def export_full_mdb(self, got_snapshot, got_session, selected, progress_callback=None):
            calls.append(("build", got_session, selected))
            return {
                "ok": True, "complete": True, "mdb_path": "target.mdb",
                "stages": [{"workflow": name, "ok": True, "result": {}}
                           for name in ("product", "articles", "class_creation",
                                        "properties_values", "text", "relations", "pricing")],
            }

    monkeypatch.setattr(
        "services.workflow_mdb_export_service.WorkflowMdbExportService", FakeCoordinator)
    monkeypatch.setattr(
        "ui.dialogs.workspace_type_dialog.ensure_workspace_type_known", lambda *a: True)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    info = MagicMock()
    monkeypatch.setattr(QMessageBox, "information", info)
    with patch.object(
        ApplicationContext, "mdb_export_session_service",
        MagicMock(get_active=lambda snap: None),
    ), patch.object(
        ApplicationContext, "maintenance_repository_info",
        new_callable=lambda: property(lambda self: {"ocd_path": "target.mdb",
                                                    "is_template": False, "name": "Ratio"}),
    ):
        page._on_build_full_mdb()

    assert calls[0] == ("begin", {"ocd_path": "target.mdb", "is_template": False, "name": "Ratio"})
    assert calls[1] == ("bind", "target.mdb", "Ratio", False)
    assert calls[2] == ("build", session, {"A1"})
    assert info.called and "Full MDB build completed" in info.call_args[0][2]



def test_build_full_mdb_recovers_product_from_reopened_project_snapshot(monkeypatch):
    # These tests cover the legacy seven-stage Product workflow (OAP), not ProductStudio's
    # combined incremental working-copy export path.
    page_module = WorkbenchModule.OAP
    page = _page()
    page._context_module = page_module
    product = Product(code="RD1", name="Desk", range_name="Ratio Desks", series_id="7")
    snapshot = Snapshot(product=product)
    snapshot.workflow_state = {"articles": {"export_selected_article_ids": ["A1"]}}
    page._context.register_pdm_snapshot(snapshot)
    page._repository_link_product = lambda: None  # project restore does not call PDM load handler
    page._product_export_runner = _SyncRunner()
    session = SimpleNamespace(
        mdb_path="target.mdb", manufacturer_id="hmx", material_mf="hmx",
        material_pk="basics", program_code="ratiodesks", package_id=246, comgroup_id=60,
    )
    calls = []

    class FakeCoordinator:
        def __init__(self, _ctx):
            pass

        def prepare_full_build_class_creation(self, got_snapshot, got_session):
            return {"ok": True}

        def export_full_mdb(self, got_snapshot, got_session, selected, progress_callback=None):
            calls.append((got_snapshot, got_session, selected))
            return {"ok": True, "complete": True, "mdb_path": "target.mdb",
                    "stages": [{"workflow": name, "ok": True, "result": {}}
                               for name in ("product", "articles", "class_creation",
                                            "properties_values", "text", "relations", "pricing")]}

    monkeypatch.setattr(
        "services.workflow_mdb_export_service.WorkflowMdbExportService", FakeCoordinator)
    monkeypatch.setattr(
        "ui.dialogs.workspace_type_dialog.ensure_workspace_type_known", lambda *a: True)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    info = MagicMock()
    monkeypatch.setattr(QMessageBox, "information", info)
    with patch.object(
        ApplicationContext, "mdb_export_session_service",
        MagicMock(get_active=lambda snap: session),
    ):
        page._on_build_full_mdb()

    assert page._loaded_product is product
    assert calls == [(snapshot, session, {"A1"})]
    assert info.called and "Full MDB build completed" in info.call_args[0][2]


def test_export_without_product_only_informs(monkeypatch):
    page = _page()
    info = MagicMock()
    monkeypatch.setattr(QMessageBox, "information", info)
    page._on_export_product_to_mdb()
    assert info.called and "Load a product first." in info.call_args[0][2]
