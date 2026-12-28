import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QPoint, QSettings, QThreadPool, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.modules import WorkbenchModule
from core.workflow import WorkflowStep
from ui.pages.module_home_page import ModuleHomePage

PRIMARY = (
    WorkbenchModule.MAINTENANCE,
    WorkbenchModule.METATYPE,
    WorkbenchModule.QA_VALIDATION,
    WorkbenchModule.OAP_STUDIO,
    WorkbenchModule.BULK_UPDATE,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _dispose_window(window) -> None:
    """Close a MainWindow and let its pages' background work (e.g. the catalogue check) finish before the next test.

    Closing alone leaves those worker threads running into later tests, which then crash inside Qt.
    """
    window.close()
    assert QThreadPool.globalInstance().waitForDone(10000)
    QCoreApplication.processEvents()


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path):
    """MainWindow saves its layout on close; keep that out of the user's registry."""
    previous = QSettings.defaultFormat()
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    QSettings.setDefaultFormat(previous)


@pytest.fixture(autouse=True)
def no_live_pdm_catalogue(monkeypatch):
    """MainWindow's Product page loads the catalogue on a worker. Without a fresh on-disk registry
    cache that is a live SQL Server query (and a cache write), so the worker's duration - and the
    10 s drain in ``_dispose_window`` - depended on the machine's PDM access. Serve an empty one."""
    from services.pdm_service import PDMService

    monkeypatch.setattr(PDMService, "get_cached_products", lambda self, force_refresh=False: [])


@pytest.fixture
def page(app):
    page = ModuleHomePage()
    page.resize(1360, 760)
    page.show()
    app.processEvents()
    yield page
    page.close()


def test_every_primary_module_tile_emits_its_module(page):
    received = []
    page.module_selected.connect(received.append)
    tiles = {tile.module: tile for tile in page._module_buttons}
    assert set(tiles) == set(PRIMARY)
    for module in PRIMARY:
        tile = tiles[module]
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=tile.rect().center())
    assert received == list(PRIMARY)


def test_click_in_shadow_margin_does_not_select(page):
    received = []
    page.module_selected.connect(received.append)
    tile = page._module_buttons[0]
    QTest.mouseClick(tile, Qt.MouseButton.LeftButton, pos=QPoint(1, 1))
    assert received == []


@pytest.mark.parametrize("size", [(800, 420), (1000, 640), (1360, 760), (1900, 1000)])
def test_tiles_keep_inside_stage_and_do_not_overlap(app, page, size):
    page.resize(*size)
    app.processEvents()
    stage = page._stage
    cards = []
    for tile in page._module_buttons:
        assert stage.rect().contains(tile.geometry())
        cards.append(tile.geometry().adjusted(*(int(tile._MARGIN * tile._scale),) * 2,
                                              *(-int(tile._MARGIN * tile._scale),) * 2))
    for i, a in enumerate(cards):
        for b in cards[i + 1:]:
            assert not a.intersects(b)


def test_main_window_still_routes_module_selection(app):
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        tile = {t.module: t for t in window._module_home._module_buttons}[WorkbenchModule.METATYPE]
        tile.click()
        assert window._active_module == WorkbenchModule.METATYPE
        window._show_module_home()
        assert window._active_module is None
    finally:
        _dispose_window(window)


@pytest.mark.parametrize("size", [(760, 400), (1000, 560), (1360, 760), (1900, 1000)])
def test_illustration_ring_stays_inside_stage_and_keeps_aspect(app, page, size):
    from ui.pages.module_home_page import _RING_CENTER, _RING_RADIUS

    page.resize(*size)
    app.processEvents()
    stage = page._stage
    s, ox, oy = stage._scale()
    cx, cy = _RING_CENTER
    left, right = ox + (cx - _RING_RADIUS) * s, ox + (cx + _RING_RADIUS) * s
    top, bottom = oy + (cy - _RING_RADIUS) * s, oy + (cy + _RING_RADIUS) * s
    assert left >= 0 and top >= 0
    assert right <= stage.width() and bottom <= stage.height()
    # one uniform scale factor: the ring stays a circle
    assert abs((right - left) - (bottom - top)) < 1e-6


def test_small_page_scrolls_instead_of_clipping(app):
    from ui.widgets.page_viewport import scrollable

    page = ModuleHomePage()
    area = scrollable(page)
    area.resize(900, 300)
    area.show()
    app.processEvents()
    try:
        assert page.height() >= page.minimumSizeHint().height()
        assert area.verticalScrollBar().maximum() > 0
    finally:
        area.close()


def test_hidden_workflow_pages_do_not_set_window_minimum_size(app):
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        tallest_page = max(
            window._stack.widget(i).minimumSizeHint().height()
            for i in range(window._stack.count())
        )
        assert tallest_page > 900  # the regression: a hidden page this tall
        assert window.minimumSizeHint().height() < 400
        assert window._stack.minimumSizeHint() == window._module_home.minimumSizeHint()
    finally:
        _dispose_window(window)


def test_oversized_window_is_fitted_to_the_screen(app):
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        window.resize(5000, 4000)
        window.show()
        window._geometry_fitted = False
        window._fit_window_to_screen()
        avail = window.screen().availableGeometry()
        frame = window.frameGeometry()
        assert frame.width() <= avail.width() and frame.height() <= avail.height()
        assert avail.contains(frame.topLeft())
    finally:
        _dispose_window(window)


def test_database_selector_lives_on_home_page_and_header_drops_pdm_status(app):
    from core.modules import module_workflows
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        selector = window._database_selector
        home = window._module_home
        assert home.isAncestorOf(selector)
        # The selector now sits in the PDM controls of the status strip, directly before the changes button.
        layout = home._pdm_controls_layout
        assert layout.indexOf(selector) == layout.indexOf(home._pdm_changes_button) - 1
        assert layout.indexOf(selector) != -1
        assert home._header_layout.indexOf(selector) == -1  # and no longer in the title header

        with pytest.raises(KeyError):
            window._app_header.indicator("pdm")
        assert {"repository", "mdb"} <= set(window._app_header._indicators)

        maintenance_pages = [window._pages[s] for s in module_workflows(WorkbenchModule.MAINTENANCE)]
        window._on_module_selected(WorkbenchModule.MAINTENANCE)
        for page in maintenance_pages:
            if getattr(page, "header", None) is None or not hasattr(page.header, "add_action"):
                continue
            assert not page._workflow_reload_button.isHidden()
            menu_labels = [action.text() for action in page._workflow_reload_menu.actions()]
            assert "Reload Workflow" in menu_labels
            if page is window._pages[WorkflowStep.PRODUCT]:
                assert "Refresh PDM" in menu_labels
            assert not page._maintenance_export_mdb_button.isHidden()

    finally:
        _dispose_window(window)


def test_main_window_class_creation_subnav_renders_and_routes(app):
    """The *visible* sidebar shows the Class Creation sub-selections and drives the page."""
    from core.enums import WorkflowStep
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        window.resize(1400, 900)
        window.show()
        {t.module: t for t in window._module_home._module_buttons}[WorkbenchModule.MAINTENANCE].click()
        window._manager.can_jump = lambda step: True  # readiness gating is not under test
        assert window._manager.jump_to(WorkflowStep.CLASS_CREATION)
        app.processEvents()
        nav = window._sidebar.nav
        group = nav.subnav(WorkflowStep.CLASS_CREATION)
        assert window._sidebar.isVisible()
        assert group.isVisible() and all(b.isVisible() and b.height() > 0 for b in group.buttons)
        page = window._pages[WorkflowStep.CLASS_CREATION]
        group.buttons[1].click()
        assert page._explorer_stack.currentIndex() == 1
        group.buttons[2].click()
        assert page._explorer_stack.currentIndex() == 2
        assert window._manager.current_step() == WorkflowStep.CLASS_CREATION
        other = next(s for s in nav.rows() if s != WorkflowStep.CLASS_CREATION
                     and window._manager.jump_to(s))
        app.processEvents()
        assert window._manager.current_step() == other and not group.isVisible()
    finally:
        _dispose_window(window)

def test_relation_export_action_is_restored_if_detached_from_shared_header(app):
    from core.enums import WorkflowStep
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        window._on_module_selected(WorkbenchModule.MAINTENANCE)
        page = window._pages[WorkflowStep.RELATION]
        button = page._maintenance_export_mdb_button
        assert page.header._actions.indexOf(button) >= 0

        # Simulate a header action layout rebuild without replacing the header
        # QWidget itself; the shared configurator must restore the export action.
        page.header._actions.removeWidget(button)
        assert page.header._actions.indexOf(button) < 0

        from core.modules import module_workflows
        window._configure_maintenance_page_actions(module_workflows(WorkbenchModule.MAINTENANCE))
        assert page.header._actions.indexOf(button) >= 0
        assert button.text() == "Export MDB"
    finally:
        _dispose_window(window)

def test_manufacturer_repository_status_shows_built_metatype_progress(page, monkeypatch):
    from types import SimpleNamespace

    from core import repository_workspace
    from services.metatype.repository_scanner import MetatypeRepositoryScanner

    monkeypatch.setattr(
        repository_workspace,
        "check_location",
        lambda path: SimpleNamespace(connected=True, path=path, detail=""),
    )

    built_by_root = {
        "hmx-root": (12, 52),
        "knoll-root": (8, 35),
    }

    def fake_scan(self, root):
        built, total = built_by_root[root]
        return SimpleNamespace(
            status=SimpleNamespace(value="ok"),
            summary=SimpleNamespace(built=built, series_count=total),
        )

    monkeypatch.setattr(MetatypeRepositoryScanner, "scan", fake_scan)
    config = SimpleNamespace(
        manufacturer_workspaces={"HM": "hm-workspace", "Knoll": "knoll-workspace"},
        metatype_repository_root="hmx-root",
        knoll_repository_workspace="knoll-root",
    )

    page._refresh_manufacturer_repository_status(config)

    assert QThreadPool.globalInstance().waitForDone(10000)
    QCoreApplication.processEvents()
    detail = page._active_repository_group._second.text()
    assert "HM (12/52)" in detail
    assert "Knoll (8/35)" in detail
    assert "Metatypes built / total series" in page._active_repository_group.toolTip()

def test_product_studio_reload_menu_fetches_mdb_pdm(app, monkeypatch):
    from core.enums import WorkflowStep
    from ui.main_window import MainWindow

    window = MainWindow()
    try:
        window._on_module_selected(WorkbenchModule.PRODUCT_STUDIO)
        page = window._pages[WorkflowStep.PRODUCT]
        workspace = page._repository_workspace

        assert workspace._refresh_pdm_btn.isHidden()
        actions = {
            action.text(): action
            for action in page._workflow_reload_menu.actions()
        }
        assert "Fetch PDM for MDB" in actions
        assert "Reload Workflow" in actions

        calls = []
        monkeypatch.setattr(
            workspace, "refresh_pdm",
            lambda force=True: calls.append(force),
        )
        actions["Fetch PDM for MDB"].trigger()
        assert calls == [True]
    finally:
        _dispose_window(window)

