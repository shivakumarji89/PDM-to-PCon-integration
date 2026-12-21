"""E. Image assets: which files the package needs, their state, import / convert / remove."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QVBoxLayout

from services.oap_studio import assets as asset_service
from ui import theme
from ui.components.action_row import ActionRow
from ui.oap_studio.common import caption, fill_table, guarded, make_button, make_table, selected_data, show_error
from ui.oap_studio.tabs import StudioTab

IMAGE_FILTER = "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff);;PNG (*.png);;All files (*.*)"
_STATE_TEXT = {"ok": "OK", "missing": "MISSING", "file-missing": "FILE NOT FOUND", "invalid": "INVALID"}


class AssetsTab(StudioTab):
    def __init__(self, session, parent=None) -> None:
        super().__init__(session, parent)
        root = QVBoxLayout(self)
        root.addWidget(caption(
            "Every image set needs a PNG for DPR 1 and DPR 2 (RGB or RGBA, 8 bit, not interlaced; tile sizes are exact). "
            "Import your own files; no placeholder images are created. “Import & convert” re-encodes and resizes a "
            "file to the slot's size when you choose it explicitly. Originals are never modified; imported files are "
            "stored next to the project file.", self))
        self.table = make_table(["Image set", "Language", "DPR", "Needs (px)", "State", "File", "Detail"], self,
                                stretch_col=6)
        self.table.setObjectName("assetTable")
        root.addWidget(self.table, 1)
        row = ActionRow(self)
        row.addWidget(make_button("Import file…", self, "primary", "Use a compliant PNG exactly as it is.",
                                  lambda: self.import_selected(False), "assetImport"))
        row.addWidget(make_button("Import & convert…", self, "secondary",
                                  "Re-encode as PNG and resize to this slot (explicit conversion).",
                                  lambda: self.import_selected(True), "assetConvert"))
        row.addWidget(make_button("Import for all DPRs…", self, "secondary",
                                  "One image for every DPR of this set and language; scaled for each.",
                                  self.import_all_dprs, "assetAllDpr"))
        row.addWidget(make_button("Remove", self, "secondary", "", self.remove_selected, "assetRemove"))
        row.addStretch(1)
        root.addWidget(row)
        self.summary = QLabel("", self)
        self.summary.setObjectName("assetSummary")
        root.addWidget(self.summary)
        self._chooser = self._choose_file

    def _choose_file(self, title: str) -> str:
        path, _ = QFileDialog.getOpenFileName(self, title, "", IMAGE_FILTER)
        return path

    def _slot_key(self):
        return selected_data(self.table)

    def import_selected(self, convert: bool) -> None:
        key = self._slot_key()
        if key is None:
            show_error(self, "Select an image slot.")
            return
        path = self._chooser("Choose the image for " + f"{key[0]} ({key[1] or 'default'}, DPR {key[2]})")
        if not path:
            return
        notes: list[str] = []
        if guarded(self, lambda: notes.extend(self.session.import_asset(key, path, convert))):
            if notes:
                show_error(self, "Imported with a note:\n" + "\n".join(notes), "Image import")
            self.changed.emit()

    def import_all_dprs(self) -> None:
        key = self._slot_key()
        if key is None:
            show_error(self, "Select a slot of the image set and language.")
            return
        path = self._chooser(f"Choose one image for all DPRs of {key[0]}")
        if path and guarded(self, lambda: self.session.import_asset_all_dprs(key[0], key[1], path)):
            self.changed.emit()

    def remove_selected(self) -> None:
        key = self._slot_key()
        if key is None:
            show_error(self, "Select an image slot.")
            return
        if guarded(self, lambda: self.session.remove_asset(key)):
            self.changed.emit()

    def refresh(self) -> None:
        if not self.session.is_open:
            fill_table(self.table, [])
            self.summary.setText("")
            return
        statuses = self.session.slot_statuses()
        rows, data = [], []
        for st in statuses:
            s = st.slot
            rows.append((s.image_id, s.language or "default", s.dpr, f"{s.width}x{s.height}" if s.width else "free",
                         _STATE_TEXT[st.state.value], st.entry.origin if st.entry else "", st.message))
            data.append(s.key)
        fill_table(self.table, rows, data)
        for r, st in enumerate(statuses):
            item = self.table.item(r, 4)
            item.setForeground(QColor(theme.WB_GREEN_DARK if st.ok else theme.WB_RED))
        ok = sum(1 for s in statuses if s.ok)
        self.summary.setText(f"{ok} of {len(statuses)} image file(s) ready." if statuses else "The design needs no images.")

    def navigate(self, where) -> bool:
        image = next((w[6:] for w in where if w.startswith("image:")), None)
        if image is None:
            return False
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).text() == image:
                self.table.selectRow(r)
                return True
        return False
