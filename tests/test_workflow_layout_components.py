"""Shared workflow layout/card components and the Maintenance comparison pilot."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget, QToolButton

from models.maintenance_snapshot import MaintenanceAlignment
from services.maintenance_parity_service import DIFFERENT, MATCH, ParityDifference, ParityReport
from ui import theme
from ui.components import (
    ActionBar,
    ActionCard,
    CardRow,
    DataCard,
    InfoCard,
    KpiCard,
    MessageCard,
    ProgressStatusCard,
    StatusCard,
    set_button_role,
)
from ui.pages.base_page import BasePage
from ui.pages.maintenance_comparison_page import MaintenanceComparisonPage


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _Ctx:
    def __init__(self, snapshot=None):
        self.maintenance_snapshot = snapshot
        # Match the snapshot slots exposed by ApplicationContext. The page
        # inspects these independently of the maintenance comparison state.
        self.active_snapshot = None
        self.pdm_snapshot = getattr(snapshot, "pdm_snapshot", None)
        self.mdb_import_snapshot = getattr(snapshot, "mdb_import_snapshot", None)


def _loaded_context(aligned=True):
    pdm = SimpleNamespace(articles=[1, 2, 3], product=SimpleNamespace(code="P1", name="Prod"))
    mdb = SimpleNamespace(articles=[1, 2], metadata=SimpleNamespace(source="x.mdb", notes="", product_code="P1"))
    state = SimpleNamespace(
        pdm_snapshot=pdm,
        mdb_import_snapshot=mdb,
        alignment=MaintenanceAlignment(status="ALIGNED" if aligned else "UNRESOLVED"),
    )
    return _Ctx(state)


# ---- shared components -------------------------------------------------------
def test_kpi_card_tone_and_value(app):
    card = KpiCard("Total", "12", "neutral")
    card.set_value("99")
    card.set_tone("danger")
    assert card.value_label.text() == "99"
    assert card.tone == "danger"
    assert theme.WB_RED_SOFT.lower() in card.styleSheet().lower()


def test_neutral_card_is_not_coloured(app):
    card = KpiCard("x", "1", "neutral")
    assert theme.WB_GREEN.lower() not in card.styleSheet().lower()
    assert theme.WB_RED.lower() not in card.styleSheet().lower()


def test_action_card_clicks_and_key(app):
    card = ActionCard("Go", "desc")
    hits = []
    card.clicked.connect(lambda: hits.append(1))
    card.show()
    QTest.mouseClick(card, Qt.MouseButton.LeftButton)
    QTest.keyClick(card, Qt.Key.Key_Return)
    assert len(hits) == 2


def test_message_card_hidden_until_message(app):
    card = MessageCard("warning")
    assert card.isHidden()
    card.show_message("Careful", "danger")
    assert not card.isHidden() and card.tone == "danger"
    card.show_message("")
    assert card.isHidden()


def test_info_card_rows_return_updatable_labels(app):
    card = InfoCard("Info")
    value = card.add_row("A", "1")
    value.setText("2")
    assert isinstance(value, QLabel) and value.text() == "2"


def test_progress_card_adopts_existing_bar(app):
    from PySide6.QtWidgets import QProgressBar

    bar = QProgressBar()
    card = ProgressStatusCard("P", bar=bar)
    assert card.bar is bar


def test_button_roles_and_actionbar_keep_signals(app):
    bar = ActionBar()
    a, b = QPushButton("Save"), QPushButton("Delete")
    clicks = []
    a.clicked.connect(lambda: clicks.append("a"))
    bar.add_group(a, role="primary")
    bar.add_group(b, role="danger")
    a.click()
    assert clicks == ["a"]
    assert a.property("wfRole") == "primary" and b.property("wfRole") == "danger"
    set_button_role(a, "bogus")
    assert a.property("wfRole") == "secondary"


def test_button_roles_standardize_push_and_tool_buttons(app):
    push = QPushButton("Export")
    split = QToolButton()
    set_button_role(push, "secondary")
    set_button_role(split, "secondary")

    for button in (push, split):
        style = button.styleSheet()
        assert button.property("wfRole") == "secondary"
        assert "min-height: 28px" in style
        assert "max-height: 28px" in style
        assert "padding: 0 12px" in style
        assert "border-radius: 6px" in style
        assert button.height() == theme.CONTROL_HEIGHT
        assert button.minimumHeight() == theme.CONTROL_HEIGHT
        assert button.maximumHeight() == theme.CONTROL_HEIGHT

    assert "QPushButton, QToolButton" in push.styleSheet()
    assert "QToolButton::menu-button" in split.styleSheet()


def test_card_row_reflows_without_clipping(app):
    from PySide6.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()  # pages host the row inside a parent layout
    QVBoxLayout(host).setContentsMargins(0, 0, 0, 0)
    row = CardRow(200)
    host.layout().addWidget(row)
    for i in range(4):
        row.add_card(KpiCard(f"k{i}", "1"))
    host.resize(1000, 100)
    host.show()
    app.processEvents()
    assert row.columns() == 4
    host.resize(450, 100)
    app.processEvents()
    assert row.columns() == 2
    host.resize(150, 100)
    app.processEvents()
    assert row.columns() == 1
    assert row.width() >= 150


def test_workflow_headers_share_fixed_height(app):
    from ui.components.workflow_layout import WorkflowHeader

    standard = WorkflowHeader("Product", "Open and engineer a product from the PDM hierarchy.")
    articles = WorkflowHeader("Articles", "Reduce articles: split base and remaining, edit reduced article and long text.")
    assert standard.height() == theme.WORKFLOW_HEADER_HEIGHT
    assert articles.height() == theme.WORKFLOW_HEADER_HEIGHT
    assert standard.minimumHeight() == articles.minimumHeight() == theme.WORKFLOW_HEADER_HEIGHT
    assert standard.maximumHeight() == articles.maximumHeight() == theme.WORKFLOW_HEADER_HEIGHT


def test_basepage_uses_shared_page_frame_by_default(app):
    page = BasePage("T", "D", show_placeholder=False)
    assert page.wf is not None
    assert page.header is page.wf.header
    assert page.header.title_label.text() == "T"
    assert page.header.description_label.text() == "D"
    assert page.wf._main.isVisibleTo(page)  # the page itself is never shown in this test


def test_every_registered_workflow_has_a_distinct_glyph():
    from ui.components.workflow_layout import workflow_glyph

    titles = (
        "Product", "Articles", "Class Creation", "Text", "Relation Object",
        "Pricing", "Pricing Relation", "Review", "Generate", "Engineering",
        "PDM ↔ MDB Comparison", "Bulk Update",
        "Create Metatype", "Property Values", "Texts", "Setup",
        "Relations / Ordering", "Final Review", "Repository Analysis",
        "CET SIF Validation", "OBX Validation",
        "Article OBX Generator (OCD Engine)", "Export PDM Data", "OAP",
    )
    glyphs = [workflow_glyph(title) for title in titles]
    assert all(glyph != "◇" for glyph in glyphs)
    assert len(glyphs) == len(set(glyphs))


def test_shared_toolbar_uses_full_available_width(app):
    from PySide6.QtWidgets import QSizePolicy
    from ui.components.shared_toolbar import SharedToolbar, SharedSourceToolbarRow

    toolbar = SharedToolbar()
    assert toolbar.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding

    row = SharedSourceToolbarRow(None, toolbar)
    assert row.layout().stretch(0) == 1


def test_shared_toolbar_standardizes_all_editor_variants(app):
    from PySide6.QtWidgets import (
        QComboBox, QDateEdit, QDateTimeEdit, QDoubleSpinBox, QLineEdit, QTimeEdit, QSpinBox,
    )
    from ui.components.shared_toolbar import SharedToolbar, standardize_toolbar_controls

    toolbar = SharedToolbar()
    controls = [
        QLineEdit(toolbar), QComboBox(toolbar), QSpinBox(toolbar),
        QDoubleSpinBox(toolbar), QDateEdit(toolbar), QTimeEdit(toolbar),
        QDateTimeEdit(toolbar), QPushButton("Apply", toolbar), QToolButton(toolbar),
    ]
    for control in controls:
        toolbar.controls_layout.addWidget(control)
    standardize_toolbar_controls(toolbar)

    assert all(control.height() == theme.CONTROL_HEIGHT for control in controls)
    assert all(
        control.minimumHeight() == theme.CONTROL_HEIGHT
        and control.maximumHeight() == theme.CONTROL_HEIGHT
        for control in controls
    )


def test_workflow_page_toolbar_expands_to_shared_width(app):
    from PySide6.QtWidgets import QSizePolicy
    from ui.components.shared_toolbar import SharedToolbar

    page = BasePage("T", "D", show_placeholder=False, workflow_layout=True)
    toolbar = SharedToolbar()
    page.wf.add_toolbar(toolbar)
    assert toolbar.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding
    assert page.wf._toolbar.layout().stretch(0) == 1


def test_basepage_workflow_layout_routes_add_content(app):
    page = BasePage("T", "D", show_placeholder=False, workflow_layout=True, content_stretch=True)
    assert page.wf is not None
    marker = QLabel("x")
    page.add_content(marker)
    assert marker.parent() is page.wf._main
    assert page.wf.header.title_label.text() == "T"


# ---- PDM ↔ MDB price comparison -----------------------------------------------
def test_price_comparison_empty_state_waits_for_pricing_and_mdb(app):
    page = MaintenanceComparisonPage(_Ctx(None))
    page.resize(1100, 700)
    page.show()

    assert page._status.text().startswith("Waiting for")
    assert "most recent computed EUR/GBP prices" in page._status.text()
    assert page.is_ready() is False
    assert isinstance(page._table, QTableWidget) and page._table.rowCount() == 0
    assert page._table.isHidden()
    assert page._table_card.width() == 350


def test_price_comparison_waits_for_computed_prices_when_sources_are_loaded(app):
    page = MaintenanceComparisonPage(_loaded_context(aligned=False))

    assert page._status.text() == "Waiting for most recent computed EUR/GBP prices."
    assert "MDB data" not in page._status.text()
    assert page.is_ready() is False
    assert not page._compare_button.isEnabled()
    assert page._table.isHidden()


def test_price_comparison_results_summarize_status_rows_and_failure(app):
    page = MaintenanceComparisonPage(_Ctx(None))
    page._comparison_currencies = ("EUR",)
    rows = [
        {"status": "Changed"},
        {"status": "Unchanged"},
        {"status": "New"},
        {"status": "Missing in PDM"},
        {"status": "Duplicate"},
    ]

    page._on_finished(rows)

    assert page._status_donut._counts == {
        "New": 1, "Missing": 1, "Changed": 1, "Unchanged": 1, "Duplicates": 1,
    }
    assert "Total price lines:</b> 5" in page._breakdown_label.text()
    assert page._price_result.text() == "Price movement: CHANGED across 2 matched lines."
    assert page._table.rowCount() == 0

    page._on_failed("boom")
    assert page._status.text() == "Price comparison failed: boom"
    assert page.wf.header.status_pill.text() == "Failed"


@pytest.mark.parametrize("size", [(1500, 900), (1000, 640), (700, 500)])
def test_price_comparison_resizes_without_clipping(app, size):
    page = MaintenanceComparisonPage(_loaded_context(aligned=False))
    page.resize(*size)
    page.show()
    app.processEvents()
    assert page.width() >= size[0]
    assert page.width() >= page.minimumWidth()
    assert page._table_card.isVisible()
    page.close()

def test_shared_design_system_exports_and_normalizes_common_controls(app):
    from PySide6.QtWidgets import QComboBox, QDateEdit, QLineEdit, QSpinBox, QWidget, QVBoxLayout
    from ui.components import ActionRow, FilterBar, SearchField
    from ui.components.workflow_styles import standardize_control_sizes

    assert ActionRow is not None and FilterBar is not None
    host = QWidget()
    layout = QVBoxLayout(host)
    search = SearchField(host, placeholder="Search records…")
    combo = QComboBox(host)
    date = QDateEdit(host)
    spin = QSpinBox(host)
    layout.addWidget(search)
    layout.addWidget(combo)
    layout.addWidget(date)
    layout.addWidget(spin)

    standardize_control_sizes(host)

    assert search.placeholderText() == "Search records…"
    assert search.isClearButtonEnabled()
    assert all(
        control.height() == theme.CONTROL_HEIGHT
        and control.minimumHeight() == theme.CONTROL_HEIGHT
        and control.maximumHeight() == theme.CONTROL_HEIGHT
        for control in (search, combo, date, spin)
    )



def test_global_control_standardizer_respects_exemptions_and_embedded_editors(app):
    from PySide6.QtWidgets import QCalendarWidget, QComboBox, QDateEdit, QLineEdit, QTableWidget, QWidget, QVBoxLayout
    from ui.components.workflow_styles import standardize_control_sizes

    root = QWidget()
    layout = QVBoxLayout(root)
    line = QLineEdit(root)
    date = QDateEdit(root)
    exempt = QLineEdit(root)
    exempt.setProperty("standardHeightExempt", True)
    table = QTableWidget(1, 1, root)
    editor = QComboBox(table)
    table.setCellWidget(0, 0, editor)
    calendar = QCalendarWidget(root)
    calendar_button = calendar.findChild(QToolButton)

    layout.addWidget(line)
    layout.addWidget(date)
    layout.addWidget(exempt)
    layout.addWidget(table)
    layout.addWidget(calendar)

    standardize_control_sizes(root)

    assert line.height() == theme.CONTROL_HEIGHT
    assert date.height() == theme.CONTROL_HEIGHT
    assert exempt.maximumHeight() != theme.CONTROL_HEIGHT
    assert editor.maximumHeight() != theme.CONTROL_HEIGHT
    if calendar_button is not None:
        assert calendar_button.maximumHeight() != theme.CONTROL_HEIGHT
