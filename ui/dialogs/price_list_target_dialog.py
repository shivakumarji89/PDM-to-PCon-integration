"""Review and rename the target price lists before a Pricing export.

One editable name per currency, prefilled from the computation year and the
MDB's existing naming. Every edit is validated live against the MDB's lists and
the computation date; OK is only enabled when every currency resolves to a list
that will be reused or created.
"""
from __future__ import annotations

from typing import Any, Sequence

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ui.components.dropdown import DropdownSelector as QComboBox
from ui.components.workflow_styles import standardize_control_sizes
from services.price_list_targets import ListTargetPlan, label_key, resolve_targets


def describe_plan(plan: ListTargetPlan) -> str:
    """Compact status shown below each currency selector."""
    if plan.errors:
        return "Cannot use this list: " + " ".join(plan.errors)
    window = f"{_day(plan.date_from)} – {_day(plan.date_to)}"
    unlinked = any("not linked" in warning.casefold() for warning in plan.warnings)
    if plan.action == "reuse":
        text = f"Using existing list · {window}"
        if unlinked:
            text += "\nNot linked to a distribution region; pCon will not read its prices."
        return text
    text = f"New list · {window}"
    if any("overlap" in warning.casefold() for warning in plan.warnings):
        text += "\nExisting lists overlap; review the previous-list choice below."
    return text


def _day(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}" if len(value) == 8 else value


class PriceListTargetDialog(QDialog):
    """Choose an existing MDB price list or explicitly create a new one per currency."""

    _CREATE_NEW = "＋ Create new price list…"

    def __init__(self, currencies: Sequence[str], names: dict[str, str],
                 existing_lists: Sequence[dict[str, Any]], linked_ids: set[str],
                 comp_date: str, parent: QWidget | None = None, region_links: Sequence[dict[str, Any]] = (),
                 product_version: str = "", version_available: bool = False,
                 update_existing: bool = True) -> None:
        super().__init__(parent)
        self.setWindowTitle("Target price lists")
        self.resize(500, 340)
        self.setMinimumWidth(500)
        self.setMaximumWidth(500)
        self._lists, self._linked, self._comp = list(existing_lists), set(linked_ids), comp_date
        self._region_links = list(region_links)
        self._currencies = list(currencies)
        self.version_available = bool(version_available)
        self.version_edit = QLineEdit(product_version, self)
        self.version_edit.setPlaceholderText("Major.Minor.Build, e.g. 1.34.0")
        self.version_edit.setMaximumWidth(180)
        version_row = QGridLayout()
        version_row.addWidget(QLabel("Product version (OCD + ODB):", self), 0, 0)
        version_row.addWidget(self.version_edit, 0, 1)
        if not self.version_available:
            self.version_edit.setEnabled(False)
            version_row.addWidget(QLabel("OCD/ODB pair unavailable; version will not be changed.", self), 0, 2)
        layout = QVBoxLayout(self)
        layout.addLayout(version_row)
        for i in range(version_row.count()):
            version_row.itemAt(i).widget().setVisible(update_existing)
        intro = QLabel(
            f"Computed: {_day(comp_date) if comp_date else 'unknown date'}. "
            "Choose a price list for each currency. New lists require export approval.",
            self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        grid = QGridLayout()
        layout.addLayout(grid)
        self.selectors: dict[str, QComboBox] = {}
        self.edits: dict[str, QLineEdit] = {}
        self.status: dict[str, QLabel] = {}
        self.predecessors: dict[str, QComboBox] = {}
        for row, ccy in enumerate(self._currencies):
            grid.addWidget(QLabel(f"{ccy} price list:", self), row, 0)
            selector = QComboBox(self)
            selector.addItem(self._CREATE_NEW, userData=None)
            currency_lists = sorted(
                (item for item in self._lists
                 if str(item.get("sys_ISOCurrencyCode") or "").strip().upper() == ccy
                 and label_key(str(item.get("com_PriceListLabel") or "")) != label_key("NOPRICE")),
                key=lambda item: (str(item.get("com_PriceListLabel") or "").casefold(),
                                  str(item.get("com_PriceListID") or "")),
            )
            for item in currency_lists:
                label = str(item.get("com_PriceListLabel") or "").strip()
                pid = item.get("com_PriceListID")
                linked = " · linked" if str(pid) in self._linked else ""
                selector.addItem(f"{label}{linked}", userData=label)
            grid.addWidget(selector, row, 1)
            edit = QLineEdit(names.get(ccy, ""), self)
            edit.setPlaceholderText(f"{'EURO' if ccy == 'EUR' else ccy}_YYYY")
            edit.setVisible(True)
            grid.addWidget(edit, row, 2)
            label = QLabel("", self)
            label.setWordWrap(True)
            grid.addWidget(label, row + len(self._currencies), 0, 1, 3)
            predecessor_label = QLabel(f"{ccy} list to end:", self)
            predecessor = QComboBox(self)
            predecessor.addItem("Do not change an existing list", userData="")
            candidates, unavailable = self._predecessor_choices(ccy)
            for old in candidates:
                pid = old.get("com_PriceListID")
                proposed_end = self._previous_day()
                predecessor.addItem(
                    f"{old.get('com_PriceListLabel')} · ends {_day(proposed_end)}",
                    userData=str(pid))
            for old, reason in unavailable:
                pid = old.get("com_PriceListID")
                predecessor.addItem(
                    f"{old.get('com_PriceListLabel')} · {reason}",
                    userData="")
                predecessor.model().item(predecessor.count() - 1).setEnabled(False)
            if len(candidates) == 1:
                predecessor.setCurrentIndex(1)
            # Explain an empty predecessor list rather than making it look as if
            # this currency was omitted from the validity workflow.
            predecessor_note = QLabel("", self)
            predecessor_note.setWordWrap(True)
            if not candidates:
                predecessor_note.setText(self._no_predecessor_message(ccy))
            grid.addWidget(predecessor_label, row + 2 * len(self._currencies), 0)
            grid.addWidget(predecessor, row + 2 * len(self._currencies), 1, 1, 2)
            grid.addWidget(predecessor_note, row + 3 * len(self._currencies), 0, 1, 3)
            # The MDB working copy never re-dates an existing list.
            for widget in (predecessor_label, predecessor, predecessor_note):
                widget.setVisible(update_existing)
            if not update_existing:
                predecessor.setCurrentIndex(0)
            self.selectors[ccy], self.edits[ccy], self.status[ccy] = selector, edit, label
            self.predecessors[ccy] = predecessor

            # Default to an existing list only when the proposed name resolves to it.
            target_key = str(names.get(ccy, "")).strip().casefold()
            match_index = next(
                (i for i in range(1, selector.count())
                 if str(selector.itemData(i) or "").strip().casefold() == target_key),
                0,
            )
            selector.setCurrentIndex(match_index)
            selector.currentIndexChanged.connect(lambda _index, currency=ccy: self._selection_changed(currency))
            edit.textChanged.connect(lambda _text, currency=ccy: self._name_edited(currency))
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.plans: dict[str, ListTargetPlan] = {}
        for ccy in self._currencies:
            self._selection_changed(ccy)
        self._revalidate()
        standardize_control_sizes(self)

    def product_version(self) -> str:
        """User-approved product-line version; blank means leave unchanged."""
        return self.version_edit.text().strip() if self.version_available else ""

    def validity_predecessors(self) -> dict[str, str]:
        """Selected predecessor id per currency; empty means no date change."""
        return {ccy: str(combo.currentData() or "") for ccy, combo in self.predecessors.items()}

    def _previous_day(self) -> str:
        from datetime import datetime, timedelta
        try:
            return (datetime.strptime(self._comp, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
        except ValueError:
            return self._comp

    def _list_end(self, row: dict[str, Any]) -> str:
        from services.price_list_targets import normalize_mdb_date, DATE_MAX
        return normalize_mdb_date(row.get("com_PriceValidTo"), DATE_MAX)

    def _no_predecessor_message(self, ccy: str) -> str:
        """Explain why no prior list is eligible for automatic closure."""
        from services.price_list_targets import normalize_mdb_date, DATE_MIN, DATE_MAX
        same_start = [
            row for row in self._lists
            if str(row.get("sys_ISOCurrencyCode") or "").strip().upper() == ccy
            and str(row.get("com_PriceListID")) in self._linked
            and normalize_mdb_date(row.get("com_PriceValidFrom"), DATE_MIN) == self._comp
        ]
        if same_start:
            labels = ", ".join(str(row.get("com_PriceListLabel")) for row in same_start)
            return (f"{labels} already starts on {_day(self._comp)}. "
                    "Reuse that list; it cannot end the day before its own start.")
        earlier = []
        for row in self._lists:
            if str(row.get("sys_ISOCurrencyCode") or "").strip().upper() != ccy:
                continue
            pid = str(row.get("com_PriceListID"))
            if pid not in self._linked:
                continue
            start = normalize_mdb_date(row.get("com_PriceValidFrom"), DATE_MIN)
            if start >= self._comp:
                continue
            earlier.append(row)
        if not earlier:
            return "No previous linked list found. No date change."
        latest = max(earlier, key=lambda row: (
            normalize_mdb_date(row.get("com_PriceValidTo"), DATE_MIN),
            normalize_mdb_date(row.get("com_PriceValidFrom"), DATE_MIN),
            str(row.get("com_PriceListID"))))
        end = self._list_end(latest)
        if end < self._previous_day():
            return f"No date change needed. Previous list already ends {_day(end)}."
        return "No clear predecessor found. Existing dates will stay unchanged."

    def _predecessor_choices(self, ccy: str) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], str]]]:
        """Show every non-NOPRICE same-currency list with an open-ended Valid To."""
        from services.price_list_targets import normalize_mdb_date, DATE_MIN, DATE_MAX
        eligible = []
        unavailable = []
        for row in self._lists:
            if str(row.get("sys_ISOCurrencyCode") or "").strip().upper() != ccy:
                continue
            if label_key(str(row.get("com_PriceListLabel") or "")) == label_key("NOPRICE"):
                continue
            end = normalize_mdb_date(row.get("com_PriceValidTo"), DATE_MIN)
            if end != DATE_MAX:
                continue
            start = normalize_mdb_date(row.get("com_PriceValidFrom"), DATE_MIN)
            if start >= self._comp:
                unavailable.append((row, f"starts {_day(start)}; cannot end before it"))
            else:
                eligible.append(row)
        key = lambda row: (
            normalize_mdb_date(row.get("com_PriceValidFrom"), DATE_MIN),
            str(row.get("com_PriceListID")))
        return sorted(eligible, key=key), sorted(unavailable, key=lambda item: key(item[0]))

    def names(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for ccy in self._currencies:
            selector = self.selectors[ccy]
            selected = selector.currentData()
            result[ccy] = str(selected if selected is not None else self.edits[ccy].text()).strip()
        return result

    def _selection_changed(self, ccy: str) -> None:
        creating = self.selectors[ccy].currentData() is None
        # If the operator explicitly switches from an existing list to "Create",
        # do not leave the selected existing label as the proposed new name.
        if creating:
            current_key = label_key(self.edits[ccy].text())
            collision = any(
                str(item.get("sys_ISOCurrencyCode") or "").strip().upper() == ccy
                and label_key(item.get("com_PriceListLabel")) == current_key
                for item in self._lists
            )
            if collision:
                year = self._comp[:4] if len(self._comp) == 8 else ""
                base = f"{'EURO' if ccy == 'EUR' else ccy}_{year}" if year else (
                    "EURO" if ccy == "EUR" else ccy)
                occupied = {
                    label_key(item.get("com_PriceListLabel")) for item in self._lists
                }
                candidate = base
                if label_key(candidate) in occupied:
                    suffix = 2
                    while label_key(f"{base}_{suffix}") in occupied:
                        suffix += 1
                    candidate = f"{base}_{suffix}"
                self.edits[ccy].setText(candidate)
        # Keep the field enabled for programmatic callers/tests; when an existing
        # list is selected it is hidden, so users cannot accidentally edit it.
        self.edits[ccy].setEnabled(True)
        self.edits[ccy].setVisible(creating)
        self._revalidate()

    def _name_edited(self, ccy: str) -> None:
        # Editing a proposed name is an explicit request to create/reuse by name,
        # not to keep routing to the previously selected list.
        selector = self.selectors[ccy]
        if selector.currentData() is not None:
            selector.setCurrentIndex(0)
        self._revalidate()

    def _revalidate(self) -> None:
        self.plans = resolve_targets(self.names(), self._lists, self._linked, self._comp)
        for ccy, plan in self.plans.items():
            self.status[ccy].setText(describe_plan(plan))
        ok = bool(self.plans) and all(p.ok for p in self.plans.values())
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)
