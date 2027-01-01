"""Actions of the MDB working-copy view.

Each function asks for input, calls one working-copy service and reports what
changed. The rules live in the services; nothing here writes an MDB file.
Every function returns True when the working copy changed.
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton,
    QVBoxLayout, QWidget,
)

from ui.workers.background_task import BackgroundTask

_NO_COPY = "Open an MDB in Repository first."


def _working(parent: QWidget, context: Any, title: str):
    working = context.mdb_working_snapshot
    if working is None:
        QMessageBox.information(parent, title, _NO_COPY)
    return working


def _offer_fetch(parent: QWidget, context: Any, title: str, reason: str,
                 again: Callable[[], None]) -> None:
    """PDM data is missing: fetch it here and run the action again."""
    if _confirm(parent, title, f"{reason}\n\nFetch PDM data now?"):
        from ui.widgets.mdb_pdm_fetch import fetch_pdm_data

        fetch_pdm_data(parent, context, again)


def _changed(context: Any) -> bool:
    context.bump_mdb_working_revision()
    return True


def _report(parent: QWidget, title: str, text: str) -> None:
    QMessageBox.information(parent, title, text)


def _confirm(parent: QWidget, title: str, text: str) -> bool:
    return QMessageBox.question(
        parent, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes


def _buttons(dialog: QDialog, accept_text: str = "OK") -> QDialogButtonBox:
    box = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dialog)
    box.button(QDialogButtonBox.StandardButton.Ok).setText(accept_text)
    box.accepted.connect(dialog.accept)
    box.rejected.connect(dialog.reject)
    return box


def _run(parent: QWidget, title: str, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
    """Run ``work`` off the GUI thread behind a modal busy indicator."""
    busy = QProgressDialog(title + "...", "", 0, 0, parent)
    busy.setWindowTitle(title)
    busy.setCancelButton(None)
    busy.setWindowModality(Qt.WindowModality.ApplicationModal)
    busy.setMinimumDuration(0)
    task = BackgroundTask(lambda _emit: work())

    def finished(result: Any) -> None:
        busy.close()
        done(result)

    def failed(message: str) -> None:
        busy.close()
        QMessageBox.critical(parent, title, message)

    task.signals.finished.connect(finished)
    task.signals.failed.connect(failed)
    busy.show()
    QThreadPool.globalInstance().start(task)


# -- Product -------------------------------------------------------------------

def product_identity(parent: QWidget, context: Any) -> bool:
    from services.working_copy_identity import (
        FIELDS, IdentityError, current_identity, establish_identity, native_identity, suggest_identity,
    )

    title = "Product Identity"
    working = _working(parent, context, title)
    if working is None:
        return False
    native = native_identity(working)
    values = current_identity(working)
    if native is None and not values.get("program_code"):
        label = str(getattr(working.product, "name", "") or "") if working.product else ""
        values = suggest_identity(label)
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    form = QFormLayout(dialog)
    form.addRow(QLabel(
        "Identity stored in the opened MDB." if native is not None
        else "This MDB is a template: set the identity of the new product.", dialog))
    edits: dict[str, QLineEdit] = {}
    for name in FIELDS:
        edits[name] = QLineEdit(values.get(name, ""), dialog)
        if native is not None and name in ("manufacturer_code", "comgroup_code", "comgroup_label"):
            edits[name].setReadOnly(True)
        form.addRow(name.replace("_", " ").title().replace("Mf", "MF").replace("Pk", "PK"), edits[name])
    form.addRow(_buttons(dialog))
    while dialog.exec() == QDialog.DialogCode.Accepted:
        entered = {name: edit.text() for name, edit in edits.items()}
        try:
            before = current_identity(working)
            try:
                after = establish_identity(working, entered)
            except IdentityError as exc:
                if "confirm the change" not in str(exc) or not _confirm(parent, title, f"{exc}\n\nReplace it?"):
                    raise
                after = establish_identity(working, entered, confirm_change=True)
        except IdentityError as exc:
            QMessageBox.warning(dialog, title, str(exc))
            continue
        return _changed(context) if native is None or after != before else False
    return False


def product_version(parent: QWidget, context: Any) -> bool:
    from services.working_copy_pricing import current_version, next_version, set_product_version

    title = "Product Version"
    working = _working(parent, context, title)
    if working is None:
        return False
    current = current_version(working)
    text, ok = QInputDialog.getText(
        parent, title, f"Version to export (current: {current or 'not set'}):",
        text=next_version(working) or current)
    if not ok or text.strip() == current:
        return False
    try:
        set_product_version(working, text.strip())
    except ValueError as exc:
        QMessageBox.warning(parent, title, str(exc))
        return False
    return _changed(context)


# -- Articles ------------------------------------------------------------------

def assign_ofml_odb(parent: QWidget, context: Any, article_ids: set[str]) -> bool:
    from services.working_copy_odb import (
        FIELDS, effective_values, ofml_type_labels, set_article_values,
    )

    title = "Assign OFML / ODB"
    working = _working(parent, context, title)
    if working is None:
        return False
    ids = [str(a.id) for a in working.articles if str(a.id) in {str(i) for i in article_ids}]
    if not ids:
        _report(parent, title, "Tick one or more articles in the Export column first.")
        return False
    values = effective_values(working)
    # A field shows a value only when every selected article shares it; blank keeps each one's own.
    shared = {}
    for name in FIELDS:
        seen = {values.get(i, {}).get(name, "") for i in ids}
        shared[name] = seen.pop() if len(seen) == 1 else ""
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    form = QFormLayout(dialog)
    form.addRow(QLabel(f"{len(ids)} article(s). A blank field is left as it is.", dialog))
    labels = ofml_type_labels(working)
    ofml = QComboBox(dialog)
    ofml.setEditable(not labels)
    ofml.addItems(["", *labels])
    ofml.setCurrentText(shared["ofml_type"])
    form.addRow("OFML Type", ofml)
    edits = {name: QLineEdit(shared[name], dialog) for name in FIELDS if name != "ofml_type"}
    for name, caption in (("odb_mf", "ODB Manufacturer"), ("odb_pk", "ODB Package"), ("odb_name", "ODB Name")):
        form.addRow(caption, edits[name])
    form.addRow(_buttons(dialog, "Assign"))
    while dialog.exec() == QDialog.DialogCode.Accepted:
        entered = {"ofml_type": ofml.currentText(), **{n: e.text() for n, e in edits.items()}}
        entered = {n: v.strip() for n, v in entered.items() if v.strip() and v.strip() != shared[n]}
        try:
            count = set_article_values(working, ids, entered) if entered else 0
        except ValueError as exc:
            QMessageBox.warning(dialog, title, str(exc))
            continue
        return _changed(context) if count else False
    return False


def reload_options(parent: QWidget, context: Any, article_ids: set[str],
                   refreshed: Callable[[], None]) -> bool:
    from services.working_copy_options import fetch_options, merge_options, product_ids_for

    title = "Reload Options"
    working = _working(parent, context, title)
    if working is None:
        return False
    pdm = context.pdm_snapshot
    if pdm is None:
        _offer_fetch(parent, context, title, "Reload Options reads the options from PDM.",
                     lambda: reload_options(parent, context, article_ids, refreshed))
        return False
    ids = {str(i) for i in article_ids} or {str(a.id) for a in working.articles}
    found, unknown = product_ids_for(context, working, pdm, ids)
    if not found:
        _report(parent, title, "PDM knows none of these articles.")
        return False
    catalogue = getattr(pdm.product, "catalogue_id", None) if pdm.product is not None else None

    def work():
        return fetch_options(context, [p for values in found.values() for p in values], catalogue)

    def done(options: dict) -> None:
        if context.mdb_working_snapshot is not working:
            return  # another MDB was opened meanwhile
        result = merge_options(working, {
            article: [o for p in products for o in options.get(p, [])]
            for article, products in found.items()})
        text = result.summary()
        if unknown:
            text += f"\n{len(unknown)} article(s) are not in PDM: " + ", ".join(unknown[:8]) + "."
        if result.modified:
            _changed(context)
            refreshed()
        _report(parent, title, text)

    _run(parent, title, work, done)
    return False


def code_schemes(parent: QWidget, context: Any) -> bool:
    from services import code_scheme_service as service

    title = "Code Schemes"
    working = _working(parent, context, title)
    if working is None:
        return False
    if not service.list_schemes(working):
        _report(parent, title, "The opened MDB has no code schemes.")
        return False
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(760, 520)
    layout = QVBoxLayout(dialog)
    chooser = QComboBox(dialog)
    for scheme in service.list_schemes(working):
        chooser.addItem(f"{scheme.name}  ({len(scheme.articles)} article(s))", scheme.name)
    layout.addWidget(chooser)
    layout.addWidget(QLabel("Property mappings, in order:", dialog))
    mappings = QListWidget(dialog)
    layout.addWidget(mappings, 1)
    row = QHBoxLayout()
    candidate = QComboBox(dialog)
    row.addWidget(candidate, 1)
    add = QPushButton("Add after selection", dialog)
    remove = QPushButton("Remove selected", dialog)
    revert = QPushButton("Revert scheme", dialog)
    for button in (add, remove, revert):
        button.setAutoDefault(False)
        row.addWidget(button)
    layout.addLayout(row)
    body = QPlainTextEdit(dialog)
    body.setReadOnly(True)
    body.setMaximumHeight(90)
    layout.addWidget(body)
    close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
    close.rejected.connect(dialog.reject)
    layout.addWidget(close)
    changed = []

    def show() -> None:
        name = chooser.currentData()
        scheme = next(s for s in service.list_schemes(working) if s.name == name)
        mappings.clear()
        mappings.addItems(scheme.mappings)
        candidate.clear()
        candidate.addItems(service.available_mappings(working, name))
        body.setPlainText(scheme.body)
        add.setEnabled(candidate.count() > 0)
        revert.setEnabled(scheme.edited)

    def selected() -> str | None:
        item = mappings.currentItem()
        return item.text() if item is not None else None

    def apply(action: Callable[[], None]) -> None:
        try:
            action()
        except service.CodeSchemeError as exc:
            QMessageBox.warning(dialog, title, str(exc))
            return
        changed.append(True)
        show()

    def remove_selected() -> None:
        mapping = selected()
        if mapping and _confirm(dialog, title, f"Remove {mapping} from the scheme?\n"
                                "Article codes built from it change."):
            apply(lambda: service.remove_mapping(working, chooser.currentData(), mapping))

    chooser.currentIndexChanged.connect(lambda _i: show())
    add.clicked.connect(lambda: apply(lambda: service.add_mapping(
        working, chooser.currentData(), candidate.currentText(), selected())))
    remove.clicked.connect(remove_selected)
    revert.clicked.connect(lambda: apply(lambda: service.revert(working, chooser.currentData())))
    show()
    dialog.exec()
    return _changed(context) if changed else False


# -- Relations and texts -------------------------------------------------------

def held_relations(parent: QWidget, context: Any) -> bool:
    from ui.widgets.held_relations import review_held_relations

    return review_held_relations(parent, context)


def rebuild_relations(parent: QWidget, context: Any) -> bool:
    from services.working_copy_rebuild import rebuild_missing_relations

    title = "Rebuild Missing Relations"
    working = _working(parent, context, title)
    if working is None:
        return False
    result = rebuild_missing_relations(context, working)
    _report(parent, title, "\n".join(
        [f"{len(result.added)} relation(s) added. Existing relations are unchanged.", *result.notes]))
    return _changed(context) if result.added else False


def fill_texts(parent: QWidget, context: Any) -> bool:
    from services.working_copy_rebuild import fill_missing_texts

    title = "Fill Missing Texts"
    working = _working(parent, context, title)
    if working is None:
        return False
    result = fill_missing_texts(working, context.mdb_import_snapshot)
    _report(parent, title,
            f"{len(result.added)} missing text(s) created from the record names (English). "
            "Existing texts are unchanged.")
    return _changed(context) if result.added else False


def generate_varcond(parent: QWidget, context: Any) -> bool:
    """The PDM VarCond workflow, with its result merged into the MDB working copy."""
    from services.pricing_relation_service import price_relation_names
    from services.working_copy_varcond import differing_relations, merge_generated_relations
    from ui.dialogs.varcond_generation_dialog import VarCondGenerationPanel
    from ui.widgets.maintenance_source_tabs import SOURCE_PDM, SourceContext

    title = "Generate VarCond Relations"
    working = _working(parent, context, title)
    if working is None:
        return False
    if context.pdm_snapshot is None:
        _offer_fetch(parent, context, title, "PDM is the source of the price relations.",
                     lambda: parent._run_mdb_tool(generate_varcond))
        return False
    if not context.pdm_snapshot.article_components:
        _report(parent, title,
                "The fetched PDM data has no SuperProduct. VarCond relations are generated "
                "for SuperProducts only.")
        return False
    source = SourceContext(context)
    source.source = SOURCE_PDM
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(1100, 700)
    layout = QVBoxLayout(dialog)
    panel = VarCondGenerationPanel(source, dialog, maintenance_check=lambda: True)
    layout.addWidget(panel.controls_widget)
    layout.addWidget(panel, 1)
    buttons = _buttons(dialog, "Add to Working Copy")
    buttons.accepted.disconnect(dialog.accept)
    layout.addWidget(buttons)
    changed = []

    parents: dict[str, list[str]] = {}

    def done(relations: list) -> None:
        replace = differing_relations(working, relations)
        if replace and not _confirm(
                dialog, title, f"{len(replace)} relation(s) already exist with another body:\n"
                + ", ".join(replace[:10]) + "\n\nReplace them? (No keeps them.)"):
            replace = []
        result = merge_generated_relations(working, relations, replace=replace, parents=parents)
        if result.modified:
            changed.append(True)
        _report(dialog, title, result.summary())

    def add() -> None:
        try:
            plan = panel.prepare_relation_export()
        except RuntimeError as exc:
            QMessageBox.information(dialog, title, str(exc))
            return
        parents.clear()
        for group, rows in plan.groups:
            parents[price_relation_names(group[len("PA_"):])[1]] = [code for code, _id in rows]
        _run(dialog, title, lambda: panel.build_relation_objects(plan), done)

    buttons.accepted.connect(add)
    # Substitutions target the MDB's property names, and stay with the working copy.
    panel.target_property_names = sorted(
        {str(p.name) for p in working.properties if p.name}, key=str.casefold)
    panel.refresh_from_snapshot()
    stored = _stored_mapping(working)
    panel.set_property_mapping(stored["exclusions"], stored["substitutions"])
    dialog.exec()
    mapping = panel.property_mapping()
    if mapping != stored and context.mdb_working_snapshot is working:
        if not isinstance(working.workflow_state, dict):
            working.workflow_state = {}
        working.workflow_state[_MAPPING_KEY] = mapping
        changed.append(True)
    return _changed(context) if changed else False


_MAPPING_KEY = "varcond_mapping"


def _stored_mapping(working: Any) -> dict:
    state = getattr(working, "workflow_state", None)
    stored = state.get(_MAPPING_KEY) if isinstance(state, dict) else None
    stored = stored if isinstance(stored, dict) else {}
    return {"exclusions": sorted(stored.get("exclusions") or []),
            "substitutions": dict(stored.get("substitutions") or {})}


# -- Pricing -------------------------------------------------------------------

def _price_list(parent: QWidget, title: str, prompt: str, lists: list) -> Any:
    names = [f"{p.label}  ({p.currency}, from {p.date_from})" for p in lists]
    name, ok = QInputDialog.getItem(parent, title, prompt, names, len(names) - 1, False)
    return lists[names.index(name)] if ok else None


def end_previous_price_list(parent: QWidget, context: Any) -> bool:
    from services.working_copy_pricing import end_price_list, predecessor_candidates

    title = "End Previous Price List"
    working = _working(parent, context, title)
    if working is None:
        return False
    followers = [p for p in working.price_lists if predecessor_candidates(working, p.id)]
    if not followers:
        _report(parent, title, "No open-ended price list has a later list of the same currency.")
        return False
    new = _price_list(parent, title, "New price list:", followers)
    if new is None:
        return False
    old = _price_list(parent, title, "List to end:", predecessor_candidates(working, new.id))
    if old is None or not _confirm(
            parent, title, f"End '{old.label}' the day before '{new.label}' starts?\n"
            "The validity of its price rows changes with it."):
        return False
    end = end_price_list(working, old.id, new.id)
    _report(parent, title, f"'{old.label}' now ends on {end}.")
    return _changed(context)


def default_price_list(parent: QWidget, context: Any) -> bool:
    from services.working_copy_pricing import set_default_price_list

    title = "Default Price List"
    working = _working(parent, context, title)
    if working is None:
        return False
    if not working.price_lists:
        _report(parent, title, "The working copy has no price list.")
        return False
    chosen = _price_list(parent, title, "Default of its distribution regions:", list(working.price_lists))
    if chosen is None:
        return False
    set_default_price_list(working, chosen.id)
    return _changed(context)
