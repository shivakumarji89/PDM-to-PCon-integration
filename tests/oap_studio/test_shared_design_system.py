"""OAP Studio must be another module of the same Workbench shell, not a parallel UI."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QGroupBox

from core.modules import WorkbenchModule
from ui.components.action_row import ActionRow
from ui.components.filter_bar import FilterBar
from ui.components.workflow_layout import WorkflowHeader
from ui.components.workflow_sections import WorkflowSection
from ui.components.workflow_shell import WorkflowSidebar
from ui.oap_studio.sections import (OAP_SECTION_KEYS, OAP_SECTIONS, OAP_STAGE_CHILDREN, OAP_STAGE_KEYS, OAP_STAGES,
                                    stage_of)
from ui.pages.oap_studio_page import OapStudioPage
from ui.pages.product_page import ProductPage


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def _window():
    from ui.oap_studio import tabs
    from ui.main_window import MainWindow
    from ui.pages.pcon_article_obx_generator_page import PconArticleObxGeneratorPage

    previous, tabs.SYNCHRONOUS = tabs.SYNCHRONOUS, True
    # The shared-shell tests do not exercise catalogue scanning. Prevent the
    # Article OBX Generator's zero-delay startup check from launching an
    # unrelated filesystem worker while these UI tests process Qt events.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(PconArticleObxGeneratorPage, "_check_catalogue", lambda self: None)
        w = MainWindow()                  # one window: building it is the expensive part
        try:
            w.resize(1500, 900)
            w.show()
            yield w
        finally:
            w.close()
            tabs.SYNCHRONOUS = previous


@pytest.fixture()
def window(_window):
    _window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    _window._on_oap_sidebar_selected("sources")
    return _window


def test_sections_are_shared_configuration():
    assert OAP_SECTION_KEYS == ("sources", "types", "design", "assets", "validation", "generation")
    assert all(isinstance(s, WorkflowSection) and s.title and s.heading and s.tip for s in OAP_SECTIONS)


def test_oap_and_product_use_the_same_shell_components(window):
    page = window._oap_studio_page
    assert isinstance(page, OapStudioPage)
    assert type(page.header) is WorkflowHeader                      # the shared header class, no OAP subclass
    assert type(window._product_page.header) is WorkflowHeader
    assert len(window.findChildren(WorkflowSidebar)) == 1           # one sidebar serves both modules
    assert window._sidebar.nav.rows().keys() == set(OAP_STAGE_KEYS)       # exactly three top-level stages
    assert len(window.findChildren(WorkflowHeader)) == len(
        {id(h) for h in window.findChildren(WorkflowHeader)})       # no OAP-private header duplicate
    assert [h for h in page.findChildren(WorkflowHeader)] == [page.header]


def test_sidebar_header_tips_and_footer_follow_the_selected_section(window):
    page = window._oap_studio_page
    for index, section in enumerate(OAP_SECTIONS):
        window._on_oap_sidebar_selected(section.step)
        assert page.tabs.currentIndex() == index
        assert page.header.title_label.text() == section.title
        assert page.header.description_label.text() == section.heading
        assert window._sidebar.tips.text_label.text() == section.tip
        assert window._sidebar.nav.rows()[stage_of(section.step)].state == "current"
        assert window._nav_footer.back_button.isEnabled() == (index > 0)
        assert window._nav_footer.continue_button.isEnabled() == (index < len(OAP_SECTIONS) - 1)


def test_footer_steps_through_sections_and_modules_leaves(window):
    page = window._oap_studio_page
    window._nav_footer.continue_button.click()
    assert page.tabs.currentIndex() == 1
    window._nav_footer.back_button.click()
    assert page.tabs.currentIndex() == 0
    window._nav_footer.modules_button.click()
    assert window._active_module is None


def test_programmatic_tab_change_keeps_sidebar_in_sync(window):
    window._oap_studio_page.tabs.setCurrentIndex(3)
    assert window._sidebar.nav.rows()["stage_design"].state == "current"
    assert window._oap_studio_page.header.title_label.text() == "Assets"


def test_switching_modules_back_and_forth_keeps_one_shell(window):
    page = window._oap_studio_page
    window._on_module_selected(WorkbenchModule.PRODUCT_STUDIO)
    assert window._stack.currentWidget() is not page
    assert "stage_source" not in window._sidebar.nav.rows()
    window._on_module_selected(WorkbenchModule.OAP_STUDIO)
    assert window._oap_studio_page is page and window._stack.currentWidget() is page


def test_sections_use_the_shared_card_and_layout_helpers(window):
    page = window._oap_studio_page
    boxes = [b for t in page._tabs for b in t.findChildren(QGroupBox)]
    assert boxes
    from ui.components.workflow_styles import group_box_qss
    assert all(b.styleSheet() == group_box_qss() for b in boxes)
    assert page.sources_tab.findChildren(FilterBar) and page.assets_tab.findChildren(ActionRow)


def test_button_rows_wrap_so_sections_never_force_horizontal_scrolling(window):
    """Font-independent: no OAP section lays two or more buttons in a rigid QHBoxLayout (they use ActionRow)."""
    from PySide6.QtWidgets import QHBoxLayout, QPushButton
    rigid = []
    for tab in window._oap_studio_page._tabs:
        for layout in tab.findChildren(QHBoxLayout):
            buttons = [layout.itemAt(i).widget() for i in range(layout.count())
                       if isinstance(layout.itemAt(i).widget(), QPushButton)]
            if len(buttons) >= 2:
                rigid.append((type(tab).__name__, [b.text() for b in buttons]))
    assert not rigid, rigid
    assert window._oap_studio_page.FIT_VIEWPORT is True


def test_filter_bar_wraps_instead_of_widening_and_search_fills_the_row():
    from PySide6.QtWidgets import QLineEdit, QPushButton
    from ui.components.dropdown import DropdownSelector
    bar = FilterBar()
    search = QLineEdit()
    bar.add_field("Repository", DropdownSelector())
    bar.add_control(QPushButton("List articles"))
    bar.add_search(search)
    bar.resize(1000, 40)
    bar.show()
    QApplication.processEvents()
    assert search.geometry().right() >= bar.width() - 4              # takes the remaining width
    bar.resize(300, 40)
    QApplication.processEvents()
    assert bar.minimumSizeHint().width() < 300 and bar.height() > 40   # wraps onto more rows



def test_design_subworkflow_uses_shared_left_sidebar(window):
    from PySide6.QtWidgets import QStackedWidget
    design = window._oap_studio_page.design_tab
    assert isinstance(design.sections, QStackedWidget)
    assert not hasattr(design, "section_nav")
    group = window._sidebar.nav.subnav("stage_design")
    inner = group.nested_groups[0]                                   # nested under the "Design" child
    assert [b.text() for b in inner.buttons] == list(design.section_names)
    window._on_oap_sidebar_selected("design")
    assert inner.isVisible()
    assert design.sections.currentIndex() == 0
    inner.buttons[3].click()
    assert design.sections.currentIndex() == 3 and inner.selected_index == 3
    inner.buttons[6].click()                                          # Live OAP tables are reachable from the sidebar
    assert design.sections.currentIndex() == 6
    design.sections.setCurrentIndex(5)
    assert inner.selected_index == 5


def test_three_stages_with_the_six_screens_as_children(window):
    nav = window._sidebar.nav
    assert [s.title for s in OAP_STAGES] == ["Source", "Design", "Validation and Generation"]
    assert list(nav.rows()) == list(OAP_STAGE_KEYS)
    titles = {s.step: s.title for s in OAP_SECTIONS}
    assert [[b.text() for b in nav.subnav(stage).buttons] for stage in OAP_STAGE_KEYS] == [
        ["Source articles", "Types"], ["Design", "Assets"], ["Validation", "Generation"]]
    assert sum(len(c) for c in OAP_STAGE_CHILDREN.values()) == len(OAP_SECTION_KEYS) == 6
    page = window._oap_studio_page
    for stage, children in OAP_STAGE_CHILDREN.items():            # every child opens its existing screen
        for index, key in enumerate(children):
            nav.subnav(stage).buttons[index].click()
            assert page.tabs.currentIndex() == OAP_SECTION_KEYS.index(key)
            assert page.header.title_label.text() == titles[key]
            assert nav.rows()[stage].state == "current"
            assert nav.subnav(stage).selected_index == index
            for other in OAP_STAGE_KEYS:                          # only the active stage claims an active child
                if other != stage:
                    assert nav.rows()[other].state != "current" and nav.subnav(other).selected_index == -1


def test_stage_click_expands_collapses_and_keeps_the_project(window):
    nav, page, session = window._sidebar.nav, window._oap_studio_page, window._oap_studio_page.session
    studio = session.studio
    window._on_oap_sidebar_selected("design")                    # remembered child of the Design stage
    window._on_oap_sidebar_selected("types")
    assert nav.subnav("stage_source").isVisible() and not nav.subnav("stage_design").isVisible()
    nav.rows()["stage_source"]._activate()                       # click the active stage: collapse
    assert not nav.subnav("stage_source").isVisible()
    assert page.tabs.currentIndex() == OAP_SECTION_KEYS.index("types")      # screen unchanged
    nav.rows()["stage_source"]._activate()
    assert nav.subnav("stage_source").isVisible()
    nav.rows()["stage_design"]._activate()                       # another stage: expands and opens its child
    assert nav.subnav("stage_design").isVisible() and page.tabs.currentIndex() == OAP_SECTION_KEYS.index("design")
    window._on_oap_sidebar_selected("assets")
    nav.rows()["stage_validate"]._activate()
    nav.rows()["stage_design"]._activate()                       # back: remembered child (Assets)
    assert page.tabs.currentIndex() == OAP_SECTION_KEYS.index("assets")
    assert page.session is session and session.studio is studio  # no new session or project


def test_footer_steps_cross_stage_boundaries(window):
    window._on_oap_sidebar_selected("types")
    window._nav_footer.continue_button.click()
    assert window._oap_studio_page.tabs.currentIndex() == OAP_SECTION_KEYS.index("design")
    assert window._sidebar.nav.rows()["stage_design"].state == "current"
    window._nav_footer.back_button.click()
    assert window._sidebar.nav.rows()["stage_source"].state == "current"


def test_reopened_project_keeps_three_stage_navigation(window, tmp_path):
    page = window._oap_studio_page
    page.session.save_as(tmp_path / "nav")
    page.session.add_type("T_Nav")
    page.session.save()
    window._on_oap_sidebar_selected("validation")
    page.session.open(page.session.path)
    page.refresh_all()
    window._on_oap_sidebar_selected("generation")
    assert window._sidebar.nav.rows()["stage_validate"].state == "current"
    assert window._sidebar.nav.subnav("stage_validate").selected_index == 1
    assert [t.name for t in page.session.studio.project.types] == ["T_Nav"]
