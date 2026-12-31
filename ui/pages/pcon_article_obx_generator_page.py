"""QA → Article OBX Generator (OCD Engine) workspace.

Fully standalone: the OCD repository folder is read directly (``OcdCatalogueService``), valid SKUs
are enumerated by the OCD Engine (``OcdArticleGenerator``) and exported with the existing OBX
serializer (``ocd_repository_obx``). No pCon plugin, SDK, launcher or running pCon.planner is involved.
See ``docs/04_Reference/pCon/Article_OBX_Generator/``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QDate, QSettings, Qt, QTimer, QSortFilterProxyModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,

    QDialog,
    QFileDialog,
    QGroupBox,
    QInputDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.filter_bar import SearchField
from ui.components.date_picker import SharedCalendarDropdown as QDateEdit
from services.article_obx.ocd_repository_obx import export_obx
from services.article_obx.validator_handoff import shared_handoff
from ui.components.dropdown import SplitDropdownButton
from ui.dialogs.basket_processing_dialog import BasketProcessingDialog
from ui.dialogs.basket_validation_dialog import BasketValidationDialog
from services.basket_validation.obx_records import read_records, ObxRecordError
from services.basket_validation import processing
from services.ocd_engine.catalogue import (
    CatalogueScan,
    OcdArticle,
    OcdCatalogueService,
    recall_loaded,
    remember_loaded,
    OcdProgram,
)
from core.repository_workspace import check_location
from services.ocd_engine.workspace_catalogue import WorkspaceCatalogueService
from services.ocd_engine.generator import (
    MODE_DEFAULT,
    MODE_FIXED,
    MODE_VARY,
    ArticleDescription,
    GenerationError,
    GenerationOutcome,
    OcdArticleGenerator,
    PropertyInfo,
    PropertyRule,
)
from services.ocd_engine.property_selection import merge_descriptions, pinned_article_warnings
from ui import theme
from ui.components._styles import primary_button_qss, secondary_button_qss
from ui.components.shared_toolbar import standardize_toolbar_controls
from ui.dialogs.progress_dialog import ProgressDialog
from ui.dialogs.property_variation_dialog import PropertyVariationDialog
from ui.pages.base_page import BasePage
from ui.components.workflow_styles import standard_layout
from ui.pages.sku_results_model import SkuResultsModel
from ui.workers.background_task import ReportedTask

_MODE_LABELS = {MODE_VARY: "Vary (auto)", MODE_FIXED: "Fixed value", MODE_DEFAULT: "Default value"}
_SETTINGS_PREFIX = "pcon_sdk_obx/"   # legacy key prefix, kept so saved settings still apply



_FABRIC_AUTOMATIC = "Automatic"


class PconArticleObxGeneratorPage(BasePage):
    """Standalone QA workspace; needs neither pCon.planner nor a PDM product.

    ``catalogue`` and ``generator_factory`` let callers substitute the repository readers.
    """

    def __init__(self, context, parent: QWidget | None = None,
                 catalogue: OcdCatalogueService | None = None,
                 generator_factory: Callable[[Path], OcdArticleGenerator] | None = None) -> None:
        super().__init__(
            title="Article OBX Generator (OCD Engine)",
            description="Select articles, generate valid SKUs, and export them to OBX.",
            parent=parent,
            show_placeholder=False,
            content_stretch=True,
        )
        self._context = context
        self._settings = QSettings()
        self._catalogue_override = catalogue
        self._generator_factory = generator_factory or OcdArticleGenerator
        self._generators: dict[Path, OcdArticleGenerator] = {}
        self._scan: CatalogueScan | None = None
        self._catalogue_reader: OcdCatalogueService | None = None
        self._catalogue_poll = QTimer(self)
        self._catalogue_poll.setInterval(300_000)
        self._catalogue_poll.timeout.connect(self._poll_catalogue)
        self._loaded_key: tuple[str, str] | None = None    # (root, fingerprint) of the catalogue now shown
        self._check_run: ReportedTask | None = None        # the silent "has the repository changed?" check

        # Manufacturer workspaces (label -> configured ``_repository``). With them, the Manufacturer selector chooses
        # one workspace and every catalogue read, article list, generation and export is confined to it. Without them
        # (or with an injected catalogue) the selector lists the manufacturers found in the one catalogue.
        config = getattr(context, "config", None)
        configured = getattr(config, "manufacturer_workspaces", None)
        self._workspaces: dict[str, str] = dict(configured) if (configured and catalogue is None) else {}
        self._workspace_services: dict[str, WorkspaceCatalogueService] = {}
        self._workspace_error = ""         # why the selected workspace cannot be used; empty when it can

        self._programs: list[OcdProgram] = []
        self._articles: list[OcdArticle] = []
        self._properties: list[PropertyInfo] = []
        self._outcome: GenerationOutcome | None = None
        self._outcome_program: OcdProgram | None = None
        self._outcome_price_date = ""
        self._validator_handoff = shared_handoff()
        self._run: ReportedTask | None = None
        self._pending_article_load = False
        self._exported_obx_paths: list[Path] = []
        self._basket_validation_dialog = None
        self._basket_processing_dialog = None

        self._build_content()
        self._fill_workspaces()
        self._set_status(self._catalogue_status, "Loading OCD catalogue automatically…")
        self.refresh()
        recalled = recall_loaded(self._catalogue_service().root) if self._catalogue_service().root else None
        if recalled is not None:
            # Another page instance already loaded this repository: show it without reading anything.
            self._loaded_key = (str(recalled.root), recalled.fingerprint)
            self._apply_scan(recalled, "Catalogue up to date")
        QTimer.singleShot(0, self, self._check_catalogue)
        self._catalogue_poll.start()

    # ------------------------------------------------------------------ build
    def _build_content(self) -> None:
        # Catalogue selection and OBX generation are one continuous workspace.
        workspace = QGroupBox("Article OBX Workspace", self)
        workspace_layout = QVBoxLayout(workspace)
        catalogue = self._build_catalogue_box()
        results = self._build_generation_box()
        # The workspace is the only framed/surfaced container. Give the two
        # inner regions transparent backgrounds so the global QWidget surface
        # rule does not paint separate grey panels behind them.
        catalogue.setObjectName("pconObxCatalogueRegion")
        catalogue.setStyleSheet(
            "QWidget#pconObxCatalogueRegion { background: transparent; border: none; }"
        )
        results.setObjectName("pconObxResultsRegion")
        results.setStyleSheet(
            "QWidget#pconObxResultsRegion { background: transparent; border: none; }"
        )
        workspace_layout.addWidget(catalogue)
        workspace_layout.addWidget(results, 1)
        self._normalize_group_boxes(workspace)
        # This is a dense data workspace, so use a tighter inset than a
        # standard content card while retaining a small breathing margin.
        workspace_layout.setContentsMargins(6, 6, 6, 6)
        workspace_layout.setSpacing(theme.SPACE_1)
        for region in (catalogue, results):
            region_layout = region.layout()
            if region_layout is not None:
                region_layout.setContentsMargins(0, 0, 0, 0)
                region_layout.setSpacing(theme.SPACE_1)
        self._content.addWidget(workspace, 1)

    def _button(self, text: str, slot, *, primary: bool = False) -> QPushButton:
        button = QPushButton(text, self)
        name = "pconObx" + "".join(part.capitalize() for part in text.replace("…", "").split())
        button.setObjectName(name)
        button.setStyleSheet(primary_button_qss(name) if primary else secondary_button_qss(name))
        button.clicked.connect(slot)
        return button

    def _build_catalogue_box(self) -> QWidget:
        box = QWidget(self)
        layout = QVBoxLayout(box)
        row = QHBoxLayout()
        row.addWidget(QLabel("Manufacturer:"))
        self._manufacturer = QComboBox(self)
        self._manufacturer.setMinimumWidth(78)
        self._manufacturer.setMaximumWidth(105)
        self._manufacturer.currentIndexChanged.connect(self._on_manufacturer_selected)
        row.addWidget(self._manufacturer)
        row.addSpacing(8)
        row.addWidget(QLabel("Currency:"))
        self._currency = QComboBox(self)
        self._currency.setEditable(True)
        self._currency.setMinimumWidth(72)
        self._currency.setMaximumWidth(100)
        self._currency.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._currency.setMinimumContentsLength(3)
        self._currency.setToolTip("Choose the pricing currency after selecting a manufacturer.")
        self._currency.clear()
        self._currency.setCurrentText("EUR")
        self._currency.setEnabled(False)
        row.addWidget(self._currency)

        row.addSpacing(8)
        row.addWidget(QLabel("Program:"))
        self._program = QComboBox(self)
        self._program.setMinimumWidth(200)
        self._program.setMaximumWidth(300)
        # activated fires even when the user re-selects the current program;
        # currentIndexChanged does not, so it cannot support an explicit reload.
        self._program_index_change_pending = False
        self._program.currentIndexChanged.connect(self._on_program_index_changed)
        self._program.activated.connect(self._on_program_activated)
        row.addWidget(self._program)
        # Series is derived from the selected program; keep its selector internal.
        self._series = QComboBox(self)
        self._series.currentIndexChanged.connect(self._on_series_changed)
        self._series.hide()
        row.addWidget(QLabel("Price date:"))
        self._price_date = QDateEdit(QDate.currentDate(), self)
        self._price_date.setCalendarPopup(True)
        self._price_date.setDisplayFormat("dd-MMM-yyyy")
        self._price_date.setMaximumWidth(140)
        row.addWidget(self._price_date)

        # Keep SKU filtering on the same compact control row as catalogue
        # configuration so the results area can use its full vertical space.
        row.addSpacing(12)
        row.addWidget(QLabel("Filter SKUs:"))
        self._result_filter = SearchField(
            self, placeholder="Article number, final SKU, variant, configuration or status",
            minimum_width=220,
        )
        row.addWidget(self._result_filter, 1)
        self._result_count = QLabel("0 SKUs", self)
        row.addWidget(self._result_count)
        row.addSpacing(8)
        # Article lists load automatically when a program or series is selected.
        # Keep the related export and validator handoff actions in one dropdown,
        # matching the compact QToolButton style used by "Load OBX..." in Validation.
        self._obx_actions_button = SplitDropdownButton(
            "OBX Actions",
            self,
            object_name="pconObxActions",
            tooltip="Export the generated OBX or prepare a temporary OBX for validation.",
        )
        from PySide6.QtWidgets import QMenu
        obx_menu = QMenu(self._obx_actions_button)
        self._export_action = obx_menu.addAction("Export OBX")
        self._export_action.triggered.connect(self._export_obx)
        self._validator_action = obx_menu.addAction("Prepare for Validator")
        self._validator_action.setToolTip(
            "Create a temporary OBX for validation; the exported OBX file is not touched.")
        self._validator_action.triggered.connect(self._prepare_for_validator)
        self._obx_actions_button.setMenu(obx_menu)
        # Both the label area and arrow open the same menu. Using the shared
        # selector-based split control makes OBX Actions visually identical
        # to Grouped while preserving menu-only behaviour.
        self._obx_actions_button.clicked.connect(
            lambda: obx_menu.popup(
                self._obx_actions_button.mapToGlobal(
                    self._obx_actions_button.rect().bottomLeft()
                )
            )
        )
        self._obx_actions_button.setEnabled(False)
        self.header.add_action(self._obx_actions_button, "secondary")
        self._basket_automation_button = self._button("Basket Automation", self._on_basket_automation, primary=True)
        self._basket_automation_button.setToolTip(
            "Automatically inspect the OBX SKU count. Up to 5,000 uses standard validation; larger files use "
            "balanced batches of no more than 5,000, with checkpoints, recovery and final validation.")
        self.header.add_action(self._basket_automation_button, "primary")
        layout.addLayout(row)
        standardize_toolbar_controls(box)
        # SharedCalendarDropdown reserves two pixels for its complete outer frame;
        # keep the neighbouring controls at the same physical height.
        row_control_height = self._price_date.height()
        for control in (self._manufacturer, self._currency, self._program, self._result_filter):
            control.setFixedHeight(row_control_height)

        self._catalogue_status = QLabel("", self)
        self._catalogue_status.setWordWrap(True)
        layout.addWidget(self._catalogue_status)

        # Article browsing/selection lives in a dialog so the generator workspace stays compact.
        self._article_dialog = QDialog(self)
        self._article_dialog.setWindowTitle("Load Articles")
        self._article_dialog.setModal(True)
        self._article_dialog.resize(900, 560)
        dialog_layout = QVBoxLayout(self._article_dialog)
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Filter:"))
        self._article_filter = SearchField(
            self._article_dialog, placeholder="Article number or label", minimum_width=180
        )
        self._article_filter.textChanged.connect(self._populate_articles)
        filter_row.addWidget(self._article_filter, 1)
        self._article_count = QLabel("0 articles", self._article_dialog)
        filter_row.addWidget(self._article_count)
        dialog_layout.addLayout(filter_row)

        self._article_table = QTableWidget(self._article_dialog)
        self._article_table.setColumnCount(4)
        self._article_table.setHorizontalHeaderLabels(["Article", "Variant Code", "Label", "Package"])
        self._article_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._article_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._article_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._article_table.setAlternatingRowColors(True)
        self._article_table.verticalHeader().setVisible(False)
        header = self._article_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._article_table.setMinimumHeight(300)
        self._article_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._article_table.itemSelectionChanged.connect(self._on_article_selection_changed)
        # Double-clicking an article selects it and completes the dialog,
        # using the same accepted handler as the Done button.
        self._article_table.itemDoubleClicked.connect(lambda *_: self._article_dialog.accept())
        dialog_layout.addWidget(self._article_table, 1)

        dialog_actions = QHBoxLayout()
        # The one manual fabric option: which property holds the fabric information. Automatic = keyword discovery
        # plus the relation evidence; the type/colour/group roles are never chosen here.
        dialog_actions.addWidget(QLabel("Fabric property:"))
        self._fabric_property = QComboBox(self._article_dialog)
        self._fabric_property.setMinimumWidth(260)
        self._fabric_property.setMaximumWidth(420)
        self._fabric_property.setToolTip(
            "Automatic finds fabric properties by the keywords \"fabric\" / \"upholstery\" in the property name or "
            "text and reads the type/colour relationship from the data. Choose a property only when automatic "
            "discovery misses or misreads it; the relations are still evaluated.")
        self._fabric_property.addItem(_FABRIC_AUTOMATIC, "")
        dialog_actions.addWidget(self._fabric_property)
        dialog_actions.addStretch(1)
        close_button = self._button("Done", self._article_dialog.accept)
        dialog_actions.addWidget(close_button)
        dialog_layout.addLayout(dialog_actions)
        self._article_dialog.accepted.connect(self._on_article_dialog_done)
        standardize_toolbar_controls(self._article_dialog)
        dialog_control_height = self._fabric_property.height()
        self._article_filter.setFixedHeight(dialog_control_height)
        close_button.setFixedHeight(dialog_control_height)
        return box

    def _build_properties_box(self) -> QGroupBox:
        box = QGroupBox("Automatic Permutation", self)
        layout = QVBoxLayout(box)
        message = QLabel(
            "The backend enumerates valid, unique SKUs from repository properties, relations, "
            "and constraints. No property inspection or SKU-count setting is required.",
            box)
        message.setWordWrap(True)
        message.setMaximumHeight(36)
        layout.addWidget(message)
        box.setMaximumHeight(78)
        return box

    def _build_generation_box(self) -> QWidget:
        box = QWidget(self)
        layout = QVBoxLayout(box)
        self._generation_status = QLabel("No generation run yet.", self)
        self._generation_status.setObjectName("pconObxGenerationStatus")
        self._generation_status.setWordWrap(True)
        self._generation_status.setStyleSheet("background: transparent; border: none;")

        # Virtual model: hundreds of thousands of SKUs are shown without building a widget item per cell.
        self._result_model = SkuResultsModel(self)
        self._result_proxy = QSortFilterProxyModel(self)
        self._result_proxy.setSourceModel(self._result_model)
        self._result_proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._result_proxy.setFilterKeyColumn(-1)
        self._result_proxy.setDynamicSortFilter(True)
        self._result_filter.textChanged.connect(self._result_proxy.setFilterFixedString)
        self._result_proxy.rowsInserted.connect(self._update_result_count)
        self._result_proxy.rowsRemoved.connect(self._update_result_count)
        self._result_proxy.modelReset.connect(self._update_result_count)
        self._result_table = QTableView(self)
        self._result_table.setModel(self._result_proxy)
        self._result_table.selectionModel().selectionChanged.connect(self._update_controls)
        self._result_table.horizontalHeader().setResizeContentsPrecision(200)
        self._result_table.verticalHeader().setDefaultSectionSize(24)
        self._result_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._result_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._result_table.setAlternatingRowColors(True)
        self._result_table.verticalHeader().setVisible(False)
        header = self._result_table.horizontalHeader()
        for column in (0, 1, 2, 3, 5, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self._result_table.setMinimumHeight(160)
        self._result_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout.addWidget(self._result_table, 1)

        actions = QHBoxLayout()
        config = getattr(self._context, "config", None)
        diagnostics_available = bool(
            self._catalogue_override is not None
            or getattr(config, "metatype_repository_root", "")
            or getattr(config, "manufacturer_workspaces", None)
            or getattr(config, "repository_workspaces", None)
        )
        self._diagnostics_button = None
        if diagnostics_available:
            self._diagnostics_button = self._button("Price Diagnostics", self._show_price_diagnostics)
            self._diagnostics_button.setToolTip("Explain the price lookup for the selected generated SKU.")
            self._diagnostics_button.setEnabled(False)
            actions.addWidget(self._diagnostics_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        footer = QVBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(theme.SPACE_1)
        # Stack status and validation messages so each uses the full
        # workspace width instead of splitting the footer into two columns.
        self._generation_status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        footer.addWidget(self._generation_status)
        self._validation_label = QLabel("", self)
        self._validation_label.setObjectName("pconObxValidationStatus")
        self._validation_label.setWordWrap(True)
        self._validation_label.setStyleSheet("background: transparent; border: none;")
        self._validation_label.hide()
        self._validation_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        footer.addWidget(self._validation_label)
        layout.addLayout(footer)
        return box

    # --------------------------------------------------------------- settings
    def _save_settings(self) -> None:
        # Export destination is selected interactively each time Export OBX is clicked.
        return

    # ------------------------------------------------------------- lifecycle
    def refresh(self) -> None:
        self._update_controls()

    def is_ready(self) -> bool:
        return True

    def _update_controls(self) -> None:
        """Enable every control only when its prerequisites are met."""
        idle = self._run is None
        has_program = self._selected_program() is not None
        has_selection = bool(self._article_table.selectedIndexes())
        usable = not self._workspace_error
        manufacturer_selected = bool(self._manufacturer.currentData())
        self._manufacturer.setEnabled(idle and self._manufacturer.count() > 0)
        # Currency is chosen after manufacturer selection, before the user
        # chooses a program. Program loading later refreshes supported options.
        self._currency.setEnabled(idle and manufacturer_selected)
        self._program.setEnabled(idle and usable and self._program.count() > 0)
        self._series.setEnabled(idle and self._series.count() > 1)
        self._article_filter.setEnabled(bool(self._articles))
        self._fabric_property.setEnabled(idle and self._fabric_property.count() > 1)
        has_exportable = usable and self._outcome is not None and bool(self._outcome.exportable)
        self._obx_actions_button.setEnabled(idle and has_exportable)
        selected_rows = self._result_table.selectionModel().selectedRows()
        if self._diagnostics_button is not None:
            self._diagnostics_button.setEnabled(
                idle and usable and bool(selected_rows) and self._outcome is not None
            )
        self._export_action.setEnabled(idle and has_exportable)
        self._validator_action.setEnabled(idle and has_exportable)
        validation_dialog = self._basket_validation_dialog
        processing_dialog = self._basket_processing_dialog
        active_basket_dialog = ((validation_dialog is not None and validation_dialog.isVisible())
                                or (processing_dialog is not None and processing_dialog.isVisible()))
        self._basket_automation_button.setEnabled(idle and not active_basket_dialog)

    def _basket_validation_files(self) -> list[Path]:
        """OBX files exported in this session that still exist; otherwise the user picks them."""
        files = [p for p in dict.fromkeys(self._exported_obx_paths) if p.is_file()]
        if files:
            return files
        picked, _ = QFileDialog.getOpenFileNames(
            self, "Basket Validation - choose OBX file(s)",
            self._settings.value(_SETTINGS_PREFIX + "outputPath", "", type=str), "OBX files (*.obx)")
        return [Path(p) for p in picked]

    def _on_basket_automation(self) -> None:
        """Select the Basket workflow from the actual <bskArticle> count in the OBX."""
        if self._run is not None and self._run.active:
            return
        files = self._basket_validation_files()
        if not files:
            self._set_status(self._catalogue_status,
                             "Basket Automation: no OBX file selected. Export OBX first or choose a file.", theme.COLOR_WARNING)
            return
        try:
            counts = [(path, len(read_records(path))) for path in files]
        except (ObxRecordError, OSError, ValueError) as exc:
            self._set_status(self._catalogue_status, f"Basket Automation could not inspect the OBX: {exc}", theme.COLOR_ERROR)
            return
        if any(count < 1 for _, count in counts):
            empty = ", ".join(path.name for path, count in counts if count < 1)
            self._set_status(self._catalogue_status, f"Basket Automation: no article records found in {empty}.", theme.COLOR_WARNING)
            return

        total = sum(count for _, count in counts)
        if all(count <= processing.MAX_BATCH for _, count in counts):
            self._set_status(
                self._catalogue_status,
                f"Basket Automation: {total:,} SKU(s) detected; starting standard validation "
                f"(maximum {processing.MAX_BATCH:,}).")
            dialog = BasketValidationDialog([path for path, _ in counts], parent=self)
            self._basket_validation_dialog = dialog
            dialog.finished.connect(lambda _=0: self._on_basket_validation_closed(dialog))
            self._update_controls()
            dialog.open()
            return

        if len(counts) == 1:
            source, sku_count = counts[0]
        else:
            oversized = [(path, count) for path, count in counts if count > processing.MAX_BATCH]
            choices = [f"{path} ({count:,} SKUs)" for path, count in oversized]
            choice, ok = QInputDialog.getItem(
                self, "Basket Automation", "Choose the oversized OBX to process as a batch job:", choices, 0, False)
            if not ok:
                return
            source, sku_count = oversized[choices.index(choice)]

        batch_count = (sku_count + processing.MAX_BATCH - 1) // processing.MAX_BATCH
        self._set_status(
            self._catalogue_status,
            f"Basket Automation: {sku_count:,} SKU(s) detected; starting {batch_count:,} balanced batch(es), "
            f"each no larger than {processing.MAX_BATCH:,}.")
        dialog = BasketProcessingDialog(source, parent=self, autostart=True)
        self._basket_processing_dialog = dialog
        dialog.finished.connect(lambda _=0: self._update_controls())
        self._update_controls()
        dialog.open()

    def _on_basket_validation_closed(self, dialog) -> None:
        self._update_controls()
        if dialog.result is not None:
            self._set_status(self._catalogue_status, f"Basket Validation: {dialog.result.overall} - {dialog.result.message}",
                             theme.COLOR_OK if dialog.result.passed else theme.COLOR_ERROR)
        elif dialog.error:
            self._set_status(self._catalogue_status, f"Basket Validation could not run: {dialog.error}", theme.COLOR_ERROR)

    # --------------------------------------------------------------- helpers
    def _progress_monitor(self) -> ProgressDialog:
        main = self.window()
        if hasattr(main, "progress_monitor"):
            return main.progress_monitor()
        dialog = getattr(self, "_progress_dialog", None)
        if dialog is None:
            dialog = ProgressDialog(self)
            self._progress_dialog = dialog
        return dialog

    def _start(self, title: str, work, finished, *, steps: int = 1, subject: str = "",
               status: QLabel | None = None, show_progress: bool = True,
               indeterminate: bool = False) -> None:
        """Run work off the GUI thread; catalogue refreshes can be silent."""
        if self._run is not None and self._run.active:
            return
        run = ReportedTask(self)
        self._run = run
        reporter = run.reporter
        reporter.begin(max(1, steps), title=title, subject=subject)
        if indeterminate:
            reporter.set_indeterminate(True)
        if show_progress:
            dialog = self._progress_monitor()
            dialog.bind(reporter)
            dialog.show()
            dialog.raise_()
        self._update_controls()

        def _done(result) -> None:
            self._run = None
            try:
                finished(result)
            finally:
                self._update_controls()
                _schedule_pending_article_load()

        target = status or self._generation_status

        def _schedule_pending_article_load() -> None:
            if self._pending_article_load:
                self._pending_article_load = False
                QTimer.singleShot(0, self, self._load_articles)

        def _failed(message: str) -> None:
            self._run = None
            self._update_controls()
            self._set_status(target, f"{title} failed: {message}", theme.COLOR_ERROR)
            self._show_error(title, f"{title} failed:\n\n{message}")
            _schedule_pending_article_load()

        def _cancelled(message: str) -> None:
            self._run = None
            self._update_controls()
            self._set_status(target, message, theme.COLOR_WARNING)
            _schedule_pending_article_load()

        run.start(lambda emit: work(reporter), finished=_done, failed=_failed, cancelled=_cancelled)

    def _show_error(self, title: str, text: str) -> None:
        """Report a failure without a nested event loop.

        A modal ``QMessageBox.critical`` runs ``exec()`` inside the worker-failure callback; if the page is
        deleted meanwhile (``deleteLater`` / parent teardown) the page and its child dialog are destroyed
        mid-``exec`` (native heap corruption). A non-blocking box owned by the page is deleted with it.
        """
        box = QMessageBox(QMessageBox.Icon.Critical, title, text, QMessageBox.StandardButton.Ok, self)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setWindowModality(Qt.WindowModality.WindowModal)
        box.open()

    @staticmethod
    def _set_status(label: QLabel, text: str, color: str | None = None) -> None:
        label.setText(text)
        label.setStyleSheet(
            f"background: transparent; border: none; color: {color};"
            if color else "background: transparent; border: none;"
        )
        label.setVisible(bool(text))

    def _catalogue_service(self) -> OcdCatalogueService:
        if self._workspaces:
            label = self._manufacturer.currentData()
            if label not in self._workspaces:
                label = next(iter(self._workspaces))
            if label not in self._workspace_services:
                self._workspace_services[label] = WorkspaceCatalogueService.for_workspace(self._workspaces[label])
            self._catalogue_reader = self._workspace_services[label]
            return self._catalogue_reader
        if self._catalogue_reader is None:
            if self._catalogue_override is not None:
                self._catalogue_reader = self._catalogue_override
            else:
                config = getattr(self._context, "config", None)
                root = getattr(config, "metatype_repository_root", "") or ""
                workspaces = getattr(config, "repository_workspaces", None) or []
                self._catalogue_reader = (WorkspaceCatalogueService(root, workspaces) if workspaces
                                          else OcdCatalogueService(root))
        return self._catalogue_reader

    def _selected_program(self) -> OcdProgram | None:
        return self._program.currentData()

    def _generator_for(self, program: OcdProgram) -> OcdArticleGenerator:
        """One generator (and so one loaded dataset) per program folder."""
        key = Path(program.db_dir)
        if key not in self._generators:
            self._generators[key] = self._generator_factory(key)
        return self._generators[key]

    def _fill_currencies(self, currencies: list[str]) -> None:
        # Currency choices must come from the selected program's price data.
        # Never carry currencies across programs or offer guessed currencies
        # when the repository has no usable price table.
        current = self._currency.currentText().strip()
        values = list(dict.fromkeys(str(value).strip() for value in currencies if str(value).strip()))
        self._currency.blockSignals(True)
        self._currency.clear()
        self._currency.addItems(values)
        if current and current in values:
            self._currency.setCurrentText(current)
        elif "EUR" in values:
            self._currency.setCurrentText("EUR")
        elif values:
            self._currency.setCurrentIndex(0)
        self._currency.blockSignals(False)

    def _selected_articles(self) -> list[OcdArticle]:
        rows = sorted({index.row() for index in self._article_table.selectedIndexes()})
        selected = []
        for row in rows:
            item = self._article_table.item(row, 0)
            article = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if article is not None:
                selected.append(article)
        return selected

    # ------------------------------------------------------- manufacturer workspace
    def _fill_workspaces(self) -> None:
        """List the configured manufacturer workspaces; start on the first one that can be reached."""
        if not self._workspaces:
            return
        self._manufacturer.blockSignals(True)
        self._manufacturer.clear()
        for label in self._workspaces:
            self._manufacturer.addItem(label, label)
        first = next((i for i, path in enumerate(self._workspaces.values()) if check_location(path).connected), 0)
        self._manufacturer.setCurrentIndex(first)
        self._manufacturer.blockSignals(False)

    def _workspace_available(self) -> bool:
        """Check the selected workspace now; when it cannot be used say why and keep QA execution disabled."""
        if not self._workspaces:
            return True
        label = self._manufacturer.currentData()
        status = check_location(self._workspaces.get(label, ""))
        was_blocked = bool(self._workspace_error)
        self._workspace_error = "" if status.connected else status.detail
        if not status.connected:
            self._set_status(self._catalogue_status,
                             f"{label} repository is not available - QA is disabled for it. {status.detail}",
                             theme.COLOR_ERROR)
        if was_blocked != bool(self._workspace_error):
            self._update_controls()
        return status.connected

    def _execution_allowed(self, title: str) -> bool:
        """False (with a message) when the selected manufacturer's workspace is unavailable."""
        if self._workspace_available():
            return True
        QMessageBox.warning(self, title,
                            f"The {self._manufacturer.currentData()} repository is not available.\n\n"
                            f"{self._workspace_error}")
        return False

    def _clear_selection_state(self) -> None:
        """Forget everything that came from the previous manufacturer: catalogue, articles, results, datasets."""
        self._scan = None
        self._programs = []
        self._loaded_key = None
        self._generators.clear()
        self._articles = []
        self._outcome = None
        self._outcome_program = None
        self._outcome_price_date = ""
        for combo in (self._program, self._series):
            combo.blockSignals(True)
            combo.clear()
            combo.blockSignals(False)
        self._article_filter.clear()
        self._populate_articles()
        self._refresh_fabric_choices()
        self._result_model.clear()
        self._set_status(self._generation_status, "No generation run yet.")
        self._set_status(self._validation_label, "")
        self._update_controls()

    def _on_manufacturer_selected(self) -> None:
        if not self._workspaces:
            self._on_manufacturer_changed()
            return
        self._clear_selection_state()
        if not self._workspace_available():
            return
        recalled = recall_loaded(self._catalogue_service().root)
        if recalled is not None:
            self._loaded_key = (str(recalled.root), recalled.fingerprint)
            self._apply_scan(recalled, "Catalogue up to date")
        self._check_catalogue()

    # -------------------------------------------------------------- catalogue
    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        self._check_catalogue()           # a check skipped while hidden happens when the page is shown

    def _poll_catalogue(self) -> None:
        if self.isVisible():              # other workflows are not interrupted by this page's housekeeping
            self._check_catalogue()

    def _check_catalogue(self) -> None:
        """Decide silently whether the loaded catalogue still matches the repository.

        Only the content fingerprint is computed (no catalogue is read, no popup shown). The catalogue is loaded -
        with its progress popup - only when the repository differs from what is shown, or nothing is shown yet.
        A failed check changes nothing, so the next check simply tries again.
        """
        if (self._run is not None and self._run.active) or (self._check_run is not None and self._check_run.active):
            return
        if not self._workspace_available():
            return
        service = self._catalogue_service()
        if service.root is None:
            self._load_catalogue()        # surfaces "no repository configured" once, as a normal load error
            return
        run = ReportedTask(self)
        self._check_run = run

        def finished(fingerprint: str) -> None:
            self._check_run = None
            if self._scan is not None and self._loaded_key == (str(service.root), fingerprint):
                self._set_status(self._catalogue_status, "Catalogue up to date")
                return
            QTimer.singleShot(0, self, self._load_catalogue)    # not from inside this task's completion callback

        def failed(message: str) -> None:
            self._check_run = None
            self._set_status(self._catalogue_status, f"Catalogue check failed: {message}", theme.COLOR_WARNING)

        def cancelled(_message: str) -> None:
            self._check_run = None

        run.start(lambda _emit: service.fingerprint(), finished=finished, failed=failed, cancelled=cancelled)

    def _load_catalogue(self) -> None:
        if self._run is not None and self._run.active:
            return
        if not self._workspace_available():
            return
        service = self._catalogue_service()
        self._set_status(self._catalogue_status, "Loading catalogue…")

        def work(reporter):
            reporter.note("Reading the OCD repository")

            def progress(done: int, total: int, name: str) -> None:
                reporter.note(f"Reading {name} ({done + 1}/{total})")

            scan = service.scan(progress)
            reporter.advance("Catalogue loaded")
            return scan

        self._start("Loading catalogue", work, self._on_catalogue_loaded,
                    subject=str(service.root or ""), status=self._catalogue_status)

    def _on_catalogue_loaded(self, scan: CatalogueScan) -> None:
        previous = self._scan
        # Recorded only after a successful load: a failed or cancelled load leaves the old key, so it is retried.
        if self._loaded_key is not None and self._loaded_key[1] != scan.fingerprint:
            self._generators.clear()      # their datasets were read from the data that has now changed
        self._loaded_key = (str(scan.root), scan.fingerprint)
        remember_loaded(scan)
        infos = getattr(self._catalogue_reader, "infos", None)
        if infos and hasattr(self._context, "repository_workspaces"):
            self._context.repository_workspaces.update(infos)
        if previous is not None and previous.root == scan.root and previous.programs == scan.programs and previous.skipped == scan.skipped:
            self._set_status(self._catalogue_status, "")
            return
        self._apply_scan(scan, "Catalogue updated automatically")

    def _apply_scan(self, scan: CatalogueScan, headline: str) -> None:
        manufacturer_id = self._manufacturer.currentData()
        old_program = self._selected_program()
        program_name = old_program.program if old_program is not None else ""
        series_id = self._series.currentData() or ""
        self._scan = scan
        self._programs = scan.programs
        if not self._workspaces:
            self._manufacturer.blockSignals(True)
            self._manufacturer.clear()
            for item in scan.manufacturers():
                self._manufacturer.addItem(item, item)
            index = self._manufacturer.findData(manufacturer_id)
            self._manufacturer.setCurrentIndex(index if index >= 0 else (0 if self._manufacturer.count() else -1))
            self._manufacturer.blockSignals(False)
        self._on_manufacturer_changed()
        if program_name:
            index = next((i for i in range(self._program.count())
                          if self._program.itemData(i).program == program_name), -1)
            if index >= 0:
                self._program.setCurrentIndex(index)
                series_index = self._series.findData(series_id)
                if series_index >= 0:
                    self._series.setCurrentIndex(series_index)
        skipped = f" {len(scan.skipped)} folder(s) without OCD data skipped." if scan.skipped else ""
        if not scan.programs:
            self._set_status(self._catalogue_status,
                             f"No OCD catalogue data found under {scan.root}.{skipped}", theme.COLOR_WARNING)
            return
        manufacturer_count = len(scan.manufacturers())
        skipped = (f"; {len(scan.skipped)} folder(s) without OCD data skipped" if scan.skipped else "")
        self._set_status(
            self._catalogue_status,
            f"{headline}: {len(scan.programs)} program(s), {manufacturer_count} manufacturer(s){skipped}",
        )

    def _on_manufacturer_changed(self) -> None:
        manufacturer_id = self._manufacturer.currentData()
        self._program.blockSignals(True)
        self._program.clear()
        if self._scan is not None and manufacturer_id:
            programs = (sorted(self._scan.programs, key=lambda p: p.program.lower()) if self._workspaces
                        else self._scan.programs_for(manufacturer_id))
            for program in programs:
                self._program.addItem(f"{program.program} ({program.article_count})", program)
        self._program.blockSignals(False)
        # Do not load the first program implicitly when only the manufacturer changes.
        # Wait until the user chooses a program.
        if not self._currency.currentText().strip():
            self._currency.setCurrentText("EUR")
        self._update_controls()
        self._on_program_changed(auto_load=False)

    def _on_program_index_changed(self, _index: int) -> None:
        """Load articles when a different program is selected from the dropdown."""
        self._program_index_change_pending = True
        self._on_program_changed()
        # QComboBox emits activated immediately after currentIndexChanged for
        # a user selection. Clear the guard after that signal pair so a
        # deliberate re-selection can still request a reload.
        QTimer.singleShot(0, self, self._clear_program_index_change_pending)

    def _clear_program_index_change_pending(self) -> None:
        self._program_index_change_pending = False

    def _on_program_activated(self, _index: int) -> None:
        """A re-selection of the current program is an explicit article reload."""
        if self._program_index_change_pending:
            self._program_index_change_pending = False
            return
        self._on_program_changed()

    def _on_program_changed(self, *, auto_load: bool = True) -> None:
        program = self._selected_program()
        self._series.blockSignals(True)
        self._series.clear()
        if program is not None:
            self._series.addItem("(all series)", "")
            for series_id in program.series_ids:
                self._series.addItem(series_id, series_id)
            if len(program.series_ids) == 1:
                self._series.setCurrentIndex(1)
        self._series.blockSignals(False)
        self._on_series_changed(auto_load=auto_load)

    def _on_series_changed(self, *, auto_load: bool = True) -> None:
        """Any change upstream invalidates the loaded articles; they must be loaded again."""
        had_articles = bool(self._articles)
        self._articles = []
        self._article_filter.clear()
        self._populate_articles()
        if had_articles:
            self._set_status(self._catalogue_status, "Selection changed - loading the selected article list…")
        elif self._selected_program() is not None:
            self._set_status(self._catalogue_status, "Loading articles for the selected program…")
        self._update_controls()
        if auto_load and self._selected_program() is not None:
            self._load_articles()

    def _load_articles(self) -> None:
        if self._run is not None and self._run.active:
            self._pending_article_load = True
            return
        if not self._execution_allowed("Load Articles"):
            return
        program = self._selected_program()
        if program is None:
            QMessageBox.information(self, "Load Articles", "Load the catalogue and choose a program first.")
            return
        series_id = self._series.currentData() or ""
        service = self._catalogue_service()
        label = f"{program.program}" + (f" / {series_id}" if series_id else "")
        self._set_status(self._catalogue_status, f"Loading articles of {label}…")

        generator = self._generator_for(program)

        def work(reporter):
            reporter.note(f"Reading catalogue articles of {label}")
            articles = service.list_articles(program, series_id)
            try:
                currencies = generator.currencies()     # prices are optional until a SKU run needs them
            except GenerationError:
                currencies = []
            reporter.advance("Articles loaded")
            return articles, currencies

        def finished(result):
            # A program/series change can start another load while this worker is
            # still running. Never let an older result overwrite the current choice.
            if self._selected_program() != program or (self._series.currentData() or "") != series_id:
                # _load_articles records the newest selection as pending while
                # this worker is active. _start drains that request after this
                # completion; do not launch a second request from this callback.
                return
            articles, currencies = result
            self._fill_currencies(currencies)
            self._on_articles_loaded(articles, label)
            # Let the user choose articles; SKU generation begins after Done.
            self._article_filter.clear()
            self._article_dialog.show()
            self._article_dialog.raise_()
            self._article_dialog.activateWindow()

        self._start("Loading articles", work, finished, subject=label, status=self._catalogue_status)

    def _on_articles_loaded(self, articles: list[OcdArticle], label: str = "") -> None:
        self._articles = list(articles)
        self._populate_articles()
        if self._articles:
            self._article_table.clearSelection()
            self._set_status(
                self._catalogue_status,
                f"Loaded {len(self._articles)} article(s) of {label}",
            )
        else:
            self._set_status(self._catalogue_status,
                             f"No articles found for {label}.", theme.COLOR_WARNING)
        self._update_controls()

    def _on_article_dialog_done(self) -> None:
        selected = self._selected_articles()
        if not selected:
            self._set_status(self._generation_status, "Select at least one article to generate SKUs.", theme.COLOR_WARNING)
            return
        self._generate()

    def _on_article_selection_changed(self) -> None:
        self._refresh_fabric_choices()
        self._update_controls()

    def _refresh_fabric_choices(self) -> None:
        """List the properties of the selected articles; keep the choice if it is still offered, else go back to Automatic."""
        wanted = self._fabric_property.currentData() or ""
        program = self._selected_program()
        numbers = [a.article_number for a in self._selected_articles()]
        choices = []
        if program is not None and numbers:
            try:
                choices = self._generator_for(program).fabric_property_choices(numbers)
            except (GenerationError, OSError, ValueError, KeyError):
                choices = []                    # the generation run reports unreadable data
        choices.sort(key=lambda c: not c.candidate)          # keyword candidates first, otherwise article order
        box = self._fabric_property
        box.blockSignals(True)
        box.clear()
        box.addItem(_FABRIC_AUTOMATIC, "")
        for choice in choices:
            box.addItem(choice.display, choice.name)
            if choice.candidate:
                box.setItemData(box.count() - 1, "Contains a fabric/upholstery keyword", Qt.ItemDataRole.ToolTipRole)
        index = box.findData(wanted) if wanted else 0
        box.setCurrentIndex(index if index >= 0 else 0)
        box.blockSignals(False)

    def _populate_articles(self) -> None:
        needle = self._article_filter.text().strip().lower()
        rows = [
            a for a in self._articles
            if not needle or needle in a.article_number.lower() or needle in a.label.lower()
        ]
        self._article_table.setRowCount(len(rows))
        for row, article in enumerate(rows):
            values = [article.article_number, "—", article.label, article.program]   # OCD has no variant code
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(article.label or value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, article)
                self._article_table.setItem(row, column, item)
        self._article_count.setText(f"{len(rows)} of {len(self._articles)} articles")
        self._update_controls()

    # ------------------------------------------------------------- generation
    def _generate(self) -> None:
        if not self._execution_allowed("Generate OBX"):
            return
        program = self._selected_program()
        articles = self._selected_articles()
        if program is None or not articles:
            QMessageBox.information(self, "Generate OBX", "Select a program and at least one article.")
            return
        generator = self._generator_for(program)
        numbers = [a.article_number for a in articles]
        self._generation_status.setText("Reading the properties of the selected articles…")

        def read(reporter):
            reporter.note("Reading the OCD data")
            return [generator.describe(number) for number in numbers]       # loads the dataset off the GUI thread

        def asked(descriptions):
            self._progress_monitor().hide()      # the popup must not sit behind the progress window
            rules = self._ask_property_rules(descriptions, numbers)
            if rules is None:
                self._set_status(self._generation_status, "Generation cancelled: no properties were selected.",
                                 theme.COLOR_WARNING)
                return
            self._run_generation(program, generator, numbers, rules)

        self._start("Reading properties", read, asked, steps=len(numbers), subject=", ".join(numbers)[:80])

    def _ask_property_rules(self, descriptions, numbers) -> list[PropertyRule] | None:
        """The popup: ``None`` = cancelled (nothing is generated), otherwise the engine rules for the choices."""
        properties = merge_descriptions(descriptions)
        if not properties:
            return []                      # nothing selectable: the engine enumerates as before
        dialog = PropertyVariationDialog(properties, numbers, self,
                                         title=f"Property Selection — {', '.join(numbers)[:60]}")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.rules()

    def _run_generation(self, program, generator, numbers, rules) -> None:
        self._save_settings()
        self._outcome = None
        self._result_model.clear()
        self._validation_label.setText("")
        self._set_status(self._generation_status, "Enumerating valid SKUs with the OCD Engine…")
        currency = self._currency.currentText().strip()
        price_date = self._price_date.date().toString("yyyy-MM-dd")
        fabric_property = self._fabric_property.currentData() or ""

        def work(reporter):
            reporter.note("Reading OCD data and generating/pricing valid SKUs")
            _ = generator.dataset
            outcome = generator.generate(
                numbers, rules, currency=currency, price_date=price_date,
                max_configurations=None, fabric_property=fabric_property, reporter=reporter)
            outcome.warnings[:0] = pinned_article_warnings(numbers, outcome, rules)
            # Everything proportional to the result size happens here, off the GUI thread; the GUI only
            # swaps a reference (see ``_on_generated``).
            reporter.note(f"Preparing {len(outcome.skus):,} valid SKU(s) for display")
            return outcome

        def finished(outcome):
            self._outcome_program, self._outcome_price_date = program, price_date
            self._on_generated(outcome)

        self._start("Generating valid SKUs", work, finished, steps=len(numbers),
                    subject=", ".join(numbers)[:80], indeterminate=True)

    def _on_generated(self, outcome: GenerationOutcome) -> None:
        self._outcome = outcome
        self._result_model.set_results(outcome.skus)
        self._update_result_count()

        incomplete = (
            f"; incomplete for {len(outcome.truncated_articles)} article(s): "
            f"{', '.join(outcome.truncated_articles)}"
            if outcome.truncated_articles else ""
        )
        summary = (
            f"Generated {len(outcome.skus):,} valid unique SKU(s) from {outcome.configurations:,} configuration(s) "
            f"across {len(outcome.selected_articles):,} selected article(s), {outcome.nodes:,} evaluated node(s)"
            f", {outcome.pruned:,} value(s) pruned"
            f"{', ' + str(outcome.invalid) + ' invalid configuration(s) rejected' if outcome.invalid else ''}"
            f"{', ' + str(outcome.duplicates) + ' duplicate SKU(s) removed' if outcome.duplicates else ''}"
            f"{incomplete}."
        )
        summary += (
            f" Automatically priced {len(outcome.exportable):,} SKU(s); "
            f"{outcome.unpriced:,} remain unpriced for {self._outcome_price_date}."
        )
        self._generation_status.setText(summary)
        self._generation_status.setStyleSheet(
            "background: transparent; border: none; "
            f"color: {theme.COLOR_OK if outcome.skus and not outcome.truncated else theme.COLOR_WARNING};")
        self._set_status(self._validation_label, " ".join(outcome.warnings[:5]))
        # one line per fabric colour decision: type, mechanism, candidates, rejections, chosen colour and why
        self._generation_status.setToolTip("\n".join(outcome.fabric_notes[:40]))
        self._update_controls()

    def _update_result_count(self, *args) -> None:
        if not hasattr(self, "_result_count"):
            return
        visible = self._result_proxy.rowCount()
        total = self._result_model.rowCount()
        selected = len(self._result_table.selectionModel().selectedRows()) if self._result_table.selectionModel() else 0
        self._result_count.setText(f"{visible:,} of {total:,} SKUs · {selected:,} selected")

    def _show_price_diagnostics(self) -> None:
        """Explain the exact repository price lookup for the selected generated SKU."""
        if not self._execution_allowed("Price Diagnostics"):
            return
        selected = self._result_table.selectionModel().selectedRows()
        if not selected or self._outcome is None or self._outcome_program is None:
            QMessageBox.information(self, "Price Diagnostics", "Select a generated SKU first.")
            return
        source_index = self._result_proxy.mapToSource(selected[0])
        sku = self._result_model.sku_at(source_index.row())
        if sku is None:
            return
        generator = self._generator_for(self._outcome_program)
        try:
            details = generator.price_diagnostics(
                sku.base_article, varconds=sku.varconds,
                currency=self._currency.currentText().strip(),
                price_date=self._outcome_price_date, factors=dict(sku.pricing_factors),
            )
        except (GenerationError, OSError, ValueError) as exc:
            details = [f"Price diagnostics could not be produced: {exc}"]
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Price Diagnostics — {sku.final_article}")
        dialog.resize(760, 520)
        layout = QVBoxLayout(dialog)
        output = QLineEdit(dialog)
        output.setReadOnly(True)
        output.setText(sku.final_article)
        layout.addWidget(output)
        from PySide6.QtWidgets import QPlainTextEdit
        text = QPlainTextEdit(dialog)
        text.setReadOnly(True)
        text.setPlainText("\\n".join(details))
        layout.addWidget(text, 1)
        close = self._button("Close", dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def _price_generated_skus(self) -> None:
        """Compatibility action: pricing is part of generation and cannot be run against an unavailable workspace."""
        if not self._execution_allowed("Price Generated SKUs"):
            return
        if self._outcome is None:
            QMessageBox.information(self, "Price Generated SKUs", "Generate SKUs first.")
            return
        QMessageBox.information(
            self, "Price Generated SKUs",
            "Pricing is performed automatically during SKU generation. Regenerate the selected articles "
            "to refresh prices for the current price date and currency.",
        )

    # ------------------------------------------------------------------ export
    def _export_obx(self) -> None:
        if not self._execution_allowed("Export OBX"):
            return
        outcome, program = self._outcome, self._outcome_program
        if outcome is None or program is None or not outcome.exportable:
            QMessageBox.information(self, "Export OBX", "Generate valid SKUs with a price first.")
            return
        suggested = self._settings.value(_SETTINGS_PREFIX + "outputPath", "generated.obx", type=str)
        path, _ = QFileDialog.getSaveFileName(
            self, "Export OBX", suggested or "generated.obx", "OBX files (*.obx)")
        if not path:
            return
        if not path.lower().endswith(".obx"):
            path += ".obx"
        if Path(path).exists():
            answer = QMessageBox.question(self, "Export OBX", f"{path} exists. Overwrite it?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._settings.setValue(_SETTINGS_PREFIX + "outputPath", path)
        skus, price_date = list(outcome.exportable), self._outcome_price_date
        series = self._series.currentData() or ""

        def work(reporter):
            reporter.note(f"Writing {len(skus)} SKU(s)")
            summary = export_obx(skus, path, manufacturer_id=program.manufacturer_id,
                                 price_date=price_date, series_id=series)
            reporter.advance("OBX written")
            return summary

        self._start("Exporting OBX", work, self._on_exported, subject=Path(path).name)

    def _prepare_for_validator(self) -> None:
        if not self._execution_allowed("Prepare for Validator"):
            return
        outcome, program = self._outcome, self._outcome_program
        if outcome is None or program is None or not outcome.exportable:
            QMessageBox.information(self, "Prepare for Validator", "Generate valid SKUs with a price first.")
            return
        skus, price_date = list(outcome.exportable), self._outcome_price_date
        series = self._series.currentData() or ""

        def work(reporter):
            reporter.note(f"Writing {len(skus)} SKU(s) to a temporary OBX")
            snapshot = self._validator_handoff.create(
                skus, manufacturer_id=program.manufacturer_id, price_date=price_date, series_id=series)
            reporter.advance("Temporary OBX written")
            return snapshot

        self._start("Preparing for Validator", work, self._on_validator_snapshot, subject=f"{len(skus)} SKU(s)")

    def _on_validator_snapshot(self, snapshot) -> None:
        text = (f"Temporary OBX ready ({snapshot.article_count} article line(s)). In OBX Validation choose "
                f"Load OBX... > Load from Article OBX Generator.")
        self._set_status(
            self._generation_status, text,
            theme.COLOR_OK if snapshot.ok else theme.COLOR_ERROR,
        )
        self._set_status(self._validation_label, " ".join(snapshot.problems))

    def _on_exported(self, summary) -> None:
        if getattr(summary, "path", None):
            self._exported_obx_paths.append(Path(summary.path))
        text = (f"Exported {summary.exported} SKU(s) to {summary.path}; "
                f"{summary.article_lines} article line(s) read back")
        if summary.skipped_unpriced:
            text += f", {summary.skipped_unpriced} unpriced SKU(s) not exported"
        self._set_status(
            self._generation_status, text + ".",
            theme.COLOR_OK if summary.ok else theme.COLOR_ERROR,
        )
        problems = list(summary.problems)
        if summary.missing_final_articles:
            problems.append("Missing: " + ", ".join(summary.missing_final_articles[:10]))
        self._set_status(self._validation_label, " ".join(problems))

