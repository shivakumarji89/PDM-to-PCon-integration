"""Workflow shell: header, sidebar, flow toolbar and the Maintenance Articles pilot."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFormLayout, QPushButton

from core.application_context import ApplicationContext
from core.enums import WorkflowStep
from core.modules import WorkbenchModule
from core.workflow import WORKFLOW_ITEMS
from models.article import Article
from models.engineering_family import EngineeringFamily
from models.member_article import MemberArticle
from models.product import Product
from models.snapshot import Snapshot
from ui.components import AppHeaderBar, WorkflowSidebar
from ui.components.flow_layout import FlowFrame
from ui.pages.articles_page import ArticlesPage
from workflow.state import WorkflowState


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path):
    previous = QSettings.defaultFormat()
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    QSettings.setDefaultFormat(previous)


class _FakeManager(QObject):
    state_changed = Signal()
    step_changed = Signal(object)

    def __init__(self, states, current):
        super().__init__()
        self.states, self.current, self.jumps = states, current, []

    def current_step(self):
        return self.current

    def step_state(self, step):
        return self.states[step]

    def jump_to(self, step):
        self.jumps.append(step)
        return True


STEPS = (WorkflowStep.PRODUCT, WorkflowStep.ARTICLES, WorkflowStep.TEXT)


def _items():
    by = {i.step: i for i in WORKFLOW_ITEMS}
    return [by[s] for s in STEPS]


def _sidebar(states, current):
    manager = _FakeManager(dict(zip(STEPS, states)), current)
    bar = WorkflowSidebar()
    bar.bind_manager(manager)
    bar.set_module("Maintenance", "desc", _items())
    return bar, manager


# ---- sidebar -----------------------------------------------------------------
def test_sidebar_states_and_current_highlight(app):
    bar, _ = _sidebar(
        [WorkflowState.COMPLETED, WorkflowState.COMPLETED, WorkflowState.BLOCKED], WorkflowStep.ARTICLES
    )
    rows = bar.nav.rows()
    assert rows[WorkflowStep.PRODUCT].state == "completed"
    assert rows[WorkflowStep.ARTICLES].state == "current"  # open step always highlighted
    assert rows[WorkflowStep.TEXT].state == "blocked"


def test_sidebar_click_goes_through_manager_and_respects_lock(app):
    bar, manager = _sidebar(
        [WorkflowState.COMPLETED, WorkflowState.READY, WorkflowState.BLOCKED], WorkflowStep.PRODUCT
    )
    bar.resize(260, 400)
    bar.show()
    rows = bar.nav.rows()
    QTest.mouseClick(rows[WorkflowStep.ARTICLES], Qt.MouseButton.LeftButton)
    QTest.mouseClick(rows[WorkflowStep.TEXT], Qt.MouseButton.LeftButton)  # locked: ignored
    assert manager.jumps == [WorkflowStep.ARTICLES]


def test_sidebar_steps_follow_declared_order_without_inventing(app):
    bar, _ = _sidebar([WorkflowState.READY] * 3, WorkflowStep.PRODUCT)
    assert list(bar.nav.rows()) == list(STEPS)
    assert bar.tips.text_label.text() == _items()[0].description


def test_sidebar_rerenders_on_manager_state(app):
    bar, manager = _sidebar([WorkflowState.READY] * 3, WorkflowStep.PRODUCT)
    manager.states[WorkflowStep.TEXT] = WorkflowState.COMPLETED
    manager.state_changed.emit()
    assert bar.nav.rows()[WorkflowStep.TEXT].state == "completed"


# ---- header ------------------------------------------------------------------
def test_header_indicators_and_settings_signal(app):
    header = AppHeaderBar()
    hits = []
    header.settings_clicked.connect(lambda: hits.append(1))
    header.set_indicator("repository", "Linked", "success")
    header.set_indicator("mdb", "Not loaded", "neutral")
    header.settings_button.click()
    assert header.indicator("repository").state_label.text() == "Linked"
    assert header.indicator("mdb").state_label.text() == "Not loaded"
    assert hits == [1]
    assert "pdm" not in header._indicators  # PDM database lives on the module home page


# ---- flow toolbar ------------------------------------------------------------
def test_flow_frame_wraps_without_clipping(app):
    frame = FlowFrame()
    buttons = [QPushButton(f"Action number {i}") for i in range(8)]
    for b in buttons:
        frame.flow.addWidget(b)
    frame.resize(1200, 40)
    frame.show()
    app.processEvents()
    wide_h = frame.height()
    frame.resize(300, 40)
    app.processEvents()
    assert frame.height() > wide_h
    for b in buttons:  # every control inside the frame
        assert frame.rect().contains(b.geometry())


# ---- Maintenance Articles pilot ----------------------------------------------
def _snapshot(n=6):
    s = Snapshot()
    s.metadata.source = "PDM"
    s.product = Product(id="1", code="HM", name="Series")
    codes = [f"HM.{1000 + i}" if i < 3 else f"HM.{1100 + i - 3}" for i in range(n)]
    s.articles = [Article(id=f"a{i}", code=code, description=f"Art {i}") for i, code in enumerate(codes)]
    s.engineering.families = [EngineeringFamily(id="f", name="Fam", members=[
        MemberArticle(id=f"m{i}", article_id=a.id, family_id="f", reduced_article=a.code[:6])
        for i, a in enumerate(s.articles)])]
    return s


_PAGES = []


@pytest.fixture(autouse=True)
def _dispose_pages(app):
    """Stop debounce timers and delete pages deterministically after each test."""
    yield
    while _PAGES:
        page = _PAGES.pop()
        page._filter_timer.stop()
        page.close()
        page.deleteLater()
    app.processEvents()


def _articles(module):
    ctx = ApplicationContext()
    # Maintenance Articles renders the MDB working copy, not the active PDM
    # snapshot. Seed both sides so the fixture matches the real workflow.
    ctx.register_mdb_import_snapshot(_snapshot())
    ctx.register_pdm_snapshot(_snapshot())
    ctx.activate_snapshot_source("pdm")
    page = ArticlesPage(ctx)
    page._active_module = module
    _PAGES.append(page)
    page.resize(1100, 700)
    page.show()
    page.refresh()
    return page


def test_articles_shell_is_maintenance_only(app):
    dev = _articles(WorkbenchModule.DEVELOPMENT)
    assert dev._shell_on is False
    assert dev._toolbar_box.isVisibleTo(dev)
    mnt = _articles(WorkbenchModule.MAINTENANCE)
    assert mnt._shell_on is True
    assert not mnt._toolbar_box.isVisibleTo(mnt)
    assert mnt._shell_toolbar.isVisibleTo(mnt)


def test_articles_shell_reverts_for_development(app):
    page = _articles(WorkbenchModule.MAINTENANCE)
    assert page._shell_on
    page._active_module = WorkbenchModule.DEVELOPMENT
    page.refresh()
    assert not page._shell_on
    assert page._toolbar_box.isVisibleTo(page)
    assert not page._shell_toolbar.isVisibleTo(page)
    assert page._table.parent() is not page._shell_hsplit
    assert page._table.minimumHeight() == 280
    # every toolbar control is back in the original layout, same order
    layout = page._toolbar_box.layout()
    restored = [layout.itemAt(i).widget() for i in range(layout.count()) if layout.itemAt(i).widget() is not None]
    assert restored == [w for w, _ in page._toolbar_widgets]


def test_articles_shell_kpis_use_real_counts(app):
    page = _articles(WorkbenchModule.MAINTENANCE)
    assert page._kpi_loaded.value_label.text() == "6"
    # The default grouped view shows one row per Base Article, not one per line item.
    assert page._kpi_shown.value_label.text() == "2"
    page._search.setText("HM.1002")
    page._apply_filter()
    # Search must retain the matching source article; the KPI reports rendered
    # data rows, which can differ from matching line items in grouped/range views.
    assert any(article.code == "HM.1002" for _family, _member, article in page._filtered)
    assert page._kpi_shown.value_label.text() == str(page._visible_table_count())
    assert page._kpi_loaded.value_label.text() == "6"


def test_articles_shell_keeps_existing_controls_and_signals(app):
    page = _articles(WorkbenchModule.MAINTENANCE)
    for name in ("_search", "_base_len_spin", "_components_btn",
                 "_view_combo"):
        assert page._shell_toolbar.isAncestorOf(getattr(page, name))
    # Rows are always grouped under Class Creation headers, so column sorting is off by design.
    assert not page._table.isSortingEnabled()
    # Current toolbar controls remain wired; the former _copy_long_btn was removed.
    assert page._components_btn.receivers("2clicked(bool)") > 0
    assert page._base_len_spin.receivers("2returnPressed()") > 0


def test_articles_selection_does_not_show_a_details_panel_in_maintenance(app):
    # The redundant Article Details panel was removed from the Maintenance shell (9615695).
    page = _articles(WorkbenchModule.MAINTENANCE)
    assert not hasattr(page, "_detail_tabs")
    assert not page._details_box.isVisibleTo(page)
    page._table.selectRow(0)
    app.processEvents()
    assert not page._details_box.isVisibleTo(page)


@pytest.mark.parametrize("size", [(1500, 900), (1000, 640), (760, 560)])
def test_articles_shell_resizes(app, size):
    page = _articles(WorkbenchModule.MAINTENANCE)
    page.resize(*size)
    app.processEvents()
    assert page._shell_card.isVisible()
    assert page._shell_toolbar.height() >= 30


def test_articles_shell_roundtrip_restores_legacy_details_and_toolbar(app):
    page = _articles(WorkbenchModule.MAINTENANCE)
    page._table.selectRow(0)
    app.processEvents()
    assert not page._details_box.isVisibleTo(page)  # no details panel in the Maintenance shell
    page._active_module = WorkbenchModule.DEVELOPMENT
    page._apply_shell(False)
    app.processEvents()
    # the selected article's details panel is back in the legacy layout
    assert page._details_box.isVisibleTo(page)
    assert page._details_box.title() == "Article Details"
    assert page._legacy_header and all(w.isVisibleTo(page) for w in page._legacy_header)
    assert not page._shell_header.isVisibleTo(page)
    # every detail label is back in the original form, the toolbar in its box
    for row, attr in enumerate(page._DETAIL_FIELDS):
        assert page._details_form.itemAt(row, QFormLayout.ItemRole.FieldRole).widget() is getattr(page, attr)
        assert page._details_form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget() is not None
    assert page._details_host.isHidden()
    assert page._search.parent() is page._toolbar_box
    # and the shell can be re-entered
    page._apply_shell(True)
    app.processEvents()
    assert page._shell_toolbar.isAncestorOf(page._search)
    assert not page._details_box.isVisibleTo(page)
    assert not any(w.isVisibleTo(page) for w in page._legacy_header)


def test_sidebar_step_text_wraps_instead_of_clipping(app):
    bar, _ = _sidebar(
        [WorkflowState.COMPLETED, WorkflowState.READY, WorkflowState.BLOCKED], WorkflowStep.ARTICLES
    )
    bar.resize(260, 600)
    bar.show()
    app.processEvents()
    row = bar.nav.rows()[WorkflowStep.ARTICLES]
    narrow = row._height_for(150)
    wide = row._height_for(400)
    assert narrow >= wide
    assert all(line for line in row._desc_lines(150))


# ---- sub-navigation ----------------------------------------------------------
SUB_STEPS = (
    WorkflowStep.PRODUCT, WorkflowStep.ARTICLES, WorkflowStep.CLASS_CREATION, WorkflowStep.TEXT,
)


def _sub_sidebar(current):
    by = {i.step: i for i in WORKFLOW_ITEMS}
    manager = _FakeManager({s: WorkflowState.READY for s in SUB_STEPS}, current)
    bar = WorkflowSidebar()
    bar.bind_manager(manager)
    bar.set_module("Maintenance", "desc", [by[s] for s in SUB_STEPS])
    bar.resize(300, 700)
    bar.show()
    QApplication.processEvents()
    return bar, manager


def test_subnav_created_only_for_steps_with_sections(app):
    from core.workflow import WORKFLOW_SUBSECTIONS
    bar, _ = _sub_sidebar(WorkflowStep.CLASS_CREATION)
    group = bar.nav.subnav(WorkflowStep.CLASS_CREATION)
    assert group is not None
    assert [b.text() for b in group.buttons] == list(WORKFLOW_SUBSECTIONS[WorkflowStep.CLASS_CREATION])
    assert group.sections == ("Attributes", "Options", "Visual / Misc")
    for step in (WorkflowStep.PRODUCT, WorkflowStep.ARTICLES, WorkflowStep.TEXT):
        assert bar.nav.subnav(step) is None


def test_subnav_is_visible_with_real_geometry_under_current_step(app):
    # Regression: the group was hidden because the *last* step's state decided its visibility.
    bar, _ = _sub_sidebar(WorkflowStep.CLASS_CREATION)
    group = bar.nav.subnav(WorkflowStep.CLASS_CREATION)
    rows = bar.nav.rows()
    assert group.isVisible()
    for button in group.buttons:
        assert button.isVisible() and button.height() > 0
    # sits directly beneath its parent row, above the next step, indented
    assert group.geometry().top() >= rows[WorkflowStep.CLASS_CREATION].geometry().bottom()
    assert group.geometry().bottom() <= rows[WorkflowStep.TEXT].geometry().top()
    assert group.buttons[0].mapTo(bar.nav, group.buttons[0].rect().topLeft()).x() > \
        rows[WorkflowStep.CLASS_CREATION].geometry().left() + 30


def test_subnav_collapses_when_another_step_is_current_and_returns(app):
    bar, manager = _sub_sidebar(WorkflowStep.CLASS_CREATION)
    group = bar.nav.subnav(WorkflowStep.CLASS_CREATION)
    manager.current = WorkflowStep.TEXT
    manager.state_changed.emit()
    assert not group.isVisible()
    manager.current = WorkflowStep.CLASS_CREATION
    manager.state_changed.emit()
    assert group.isVisible()


def test_subnav_selection_defaults_switches_and_emits_without_changing_step(app):
    bar, manager = _sub_sidebar(WorkflowStep.CLASS_CREATION)
    group = bar.nav.subnav(WorkflowStep.CLASS_CREATION)
    seen = []
    bar.subsection_selected.connect(lambda step, i: seen.append((step, i)))
    assert group.selected_index == 0 and group.buttons[0].isChecked()
    QTest.mouseClick(group.buttons[2], Qt.MouseButton.LeftButton)
    assert seen == [(WorkflowStep.CLASS_CREATION, 2)]
    assert group.selected_index == 2
    assert [b.isChecked() for b in group.buttons] == [False, False, True]
    assert manager.jumps == []  # parent workflow step untouched


def test_subnav_selection_survives_collapse_and_step_rebuild(app):
    bar, manager = _sub_sidebar(WorkflowStep.CLASS_CREATION)
    bar.nav.subnav(WorkflowStep.CLASS_CREATION).buttons[1].click()
    manager.current = WorkflowStep.TEXT
    manager.state_changed.emit()
    manager.current = WorkflowStep.CLASS_CREATION
    manager.state_changed.emit()
    assert bar.nav.subnav(WorkflowStep.CLASS_CREATION).selected_index == 1
    by = {i.step: i for i in WORKFLOW_ITEMS}
    bar.set_module("Maintenance", "desc", [by[s] for s in SUB_STEPS])
    assert bar.nav.subnav(WorkflowStep.CLASS_CREATION).selected_index == 1


def test_steps_without_subnav_and_parent_navigation_unchanged(app):
    bar, manager = _sub_sidebar(WorkflowStep.ARTICLES)
    assert not bar.nav.subnav(WorkflowStep.CLASS_CREATION).isVisible()
    QTest.mouseClick(bar.nav.rows()[WorkflowStep.TEXT], Qt.MouseButton.LeftButton)
    assert manager.jumps == [WorkflowStep.TEXT]


def test_main_window_routes_subsection_to_page_hook(app):
    from ui.main_window import MainWindow

    class _Page:
        def __init__(self):
            self.calls = []

        def select_subsection(self, index):
            self.calls.append(index)

    class _Host:
        _pages = {WorkflowStep.CLASS_CREATION: _Page(), WorkflowStep.TEXT: object()}

    MainWindow._on_subsection_selected(_Host, WorkflowStep.CLASS_CREATION, 1)
    MainWindow._on_subsection_selected(_Host, WorkflowStep.TEXT, 1)  # page without the hook: ignored
    MainWindow._on_subsection_selected(_Host, WorkflowStep.PRODUCT, 0)  # unknown page: ignored
    assert _Host._pages[WorkflowStep.CLASS_CREATION].calls == [1]


def test_class_creation_page_subsection_hook_switches_explorer(app):
    from test_maintenance_snapshot_consistency import _context
    from ui.pages.class_creation_page import ClassCreationPage

    page = ClassCreationPage(_context())
    stack = page._explorer_stack
    assert stack.count() == 3 and stack.currentIndex() == 0
    for index in (2, 1, 0):
        page.select_subsection(index)
        assert stack.currentIndex() == index
    page.select_subsection(9)  # out of range: ignored
    assert stack.currentIndex() == 0
