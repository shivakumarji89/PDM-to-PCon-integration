"""Plan and apply approved Import & Compare changes to Class Creation classes.

* ``build_plan`` is read-only: it turns comparison rows into a reviewable list of changes.
* ``apply_changes`` is the ONLY function that mutates the snapshot, and only for the change ids
  the user approved. It re-validates each change against the live state first.

Only the Class Creation classes (``snapshot.engineering.classes``) are ever modified - never the
PDM source data (``snapshot.properties`` / ``options`` / values). Nothing is ever removed, and an
empty Excel cell never changes anything.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from models.import_compare import (
    CODE_DIFF, DESC_DIFF, EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, PDM_ONLY_PROPERTY, CompareRow,
    PlannedChange,
)
from services.engineering import class_naming
from services.import_compare.parser import norm
from services.order_code_resolution_service import order_code_property_ids, resolve_properties

MERGE = "Merge"
OVERWRITE = "Overwrite"


@dataclass
class ApplyResult:
    applied: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)   # (description, reason)


def _assignment(cls, property_id):
    return next((a for a in cls.properties if str(a.property_id) == str(property_id)), None)


_NON_ATTRIBUTE_KINDS = (class_naming.OPTION, class_naming.VISUAL)


def _attribute_classes(classes):
    """Option and Visual classes are never touched by Import & Compare."""
    return [c for c in classes if class_naming.class_kind(c.name) not in _NON_ATTRIBUTE_KINDS]


def _is_attribute_property(snapshot, property_id: str) -> bool:
    pid = str(property_id)
    return any(str(p.id) == pid for p in snapshot.properties) and not any(
        str(o.id) == pid for o in (snapshot.options or []))


def _target_classes(classes, base: str, property_id: str, is_option: bool,
                   target_class_ids: set[str] | None = None):
    """Resolve only classes applicable to the selected base/article scope.

    A supplied ID set is authoritative, including an empty set. Never fall back
    to product-wide classes when the active grouping basis has no target.
    """
    classes = _attribute_classes(classes)
    if target_class_ids is not None:
        allowed = {str(value) for value in target_class_ids}
        scoped = [c for c in classes if str(c.id) in allowed]
        holding = [c for c in scoped if _assignment(c, property_id) is not None]
        add_to = None if holding else next(
            (c for c in scoped if class_naming.class_kind(c.name) == class_naming.ATTRIBUTE), None)
        return holding, add_to
    # Compatibility for direct service callers without a resolved article scope.
    scoped = [c for c in classes if base and norm(class_naming.class_token(c.name)) == norm(base)
              and class_naming.class_kind(c.name)]
    pool = scoped or list(classes)
    holding = [c for c in pool if _assignment(c, property_id) is not None]
    add_to = None if holding else next(
        (c for c in scoped if class_naming.class_kind(c.name) == class_naming.ATTRIBUTE), None)
    return holding, add_to


def build_plan(snapshot, rows: list[CompareRow], mode: str, base: str = "",
               target_class_ids: set[str] | None = None) -> list[PlannedChange]:
    """Read-only. ``mode`` is MERGE or OVERWRITE; they differ only in which differences start ticked
    (Overwrite: all; Merge: additions only) - the user can change every tick before confirming."""
    classes = list(snapshot.engineering.classes) if snapshot.engineering else []
    overwrite = mode == OVERWRITE
    plan: list[PlannedChange] = []

    def add(**kw) -> PlannedChange:
        change = PlannedChange(id=len(plan) + 1, **kw)
        plan.append(change)
        return change

    # PDM values per property, as seen in the comparison (used when a property is not yet in a class).
    pdm_values: dict[str, list[tuple[str, str, str]]] = {}
    for r in rows:
        if r.kind == "value" and r.property_id and r.value_id:
            pdm_values.setdefault(r.property_id, []).append((r.value_id, r.pdm_code, r.pdm_desc))

    plans_for_prop: dict[str, tuple[list, object]] = {}
    added_props: set[tuple[str, str]] = set()

    for r in rows:
        label = r.property_label
        if r.is_option or (r.property_id and not _is_attribute_property(snapshot, r.property_id)):
            continue   # Attribute-only: Options are never planned
        if r.kind == "property":
            if r.status == EXCEL_ONLY_PROPERTY:
                add(action="info", description=f"Property '{label}' is not in PDM - it cannot be created from here.",
                    property_name=label, blocked="Excel-only property: PDM source data is never changed.")
            elif r.property_id and r.status != PDM_ONLY_PROPERTY:   # PDM-only: Excel says nothing
                if r.status in (DESC_DIFF, CODE_DIFF):
                    add(action="info", description=f"Property '{label}': {r.status.lower()} "
                        f"(PDM '{r.pdm_desc}'/'{r.pdm_code}' vs Excel '{r.xl_desc}'/'{r.xl_code}').",
                        property_name=label, property_id=r.property_id,
                        blocked="Property names/codes are PDM source data - not changed.")
                if r.property_id not in plans_for_prop:
                    plans_for_prop[r.property_id] = _target_classes(classes, base, r.property_id, r.is_option, target_class_ids)
                holding, add_to = plans_for_prop[r.property_id]
                if not holding and add_to is not None and (add_to.id, r.property_id) not in added_props:
                    added_props.add((add_to.id, r.property_id))
                    add(action="add_property", class_name=add_to.name, class_id=add_to.id,
                        property_id=r.property_id, property_name=label, default_checked=True,
                        description=f"Add property '{label}' to {add_to.name} (values seeded from PDM).")
            continue
        if r.status not in (EXCEL_ONLY_VALUE, DESC_DIFF, CODE_DIFF) or not r.property_id:
            continue   # (values of an Excel-only property are covered by its single info row)
        if r.property_id not in plans_for_prop:
            plans_for_prop[r.property_id] = _target_classes(classes, base, r.property_id, r.is_option)
        holding, add_to = plans_for_prop[r.property_id]
        if not holding and add_to is None:
            add(action="info", description=f"{label}: '{r.xl_desc}' ({r.xl_code})", property_id=r.property_id,
                property_name=label, blocked="No Class Creation class carries this property"
                + (f" for base article {base}." if base else "."))
            continue
        targets = holding or [add_to]
        for cls in targets:
            a = _assignment(cls, r.property_id)
            if a is None:   # property will be added first; its values seed from PDM
                if (cls.id, r.property_id) not in added_props:
                    added_props.add((cls.id, r.property_id))
                    add(action="add_property", class_name=cls.name, class_id=cls.id,
                        property_id=r.property_id, property_name=label, default_checked=True,
                        description=f"Add property '{label}' to {cls.name} (values seeded from PDM).")
                vals = [(i, c, d) for i, c, d in pdm_values.get(r.property_id, [])]
            else:
                vals = [(v.value_id, v.code, v.value) for v in a.values]
            by_code = {c: (i, d) for i, c, d in vals}
            by_id = {i: (c, d) for i, c, d in vals if i}
            existing_desc = {norm(d): c for _i, c, d in vals}
            common = dict(class_name=cls.name, class_id=cls.id, property_id=r.property_id, property_name=label)
            if r.status == EXCEL_ONLY_VALUE:
                code = r.xl_code.strip()
                if not code:
                    add(action="add_value", value=r.xl_desc, description=f"{label}: add '{r.xl_desc}'",
                        blocked="Excel value has no code (empty cells are never guessed).", **common)
                elif code in by_code:
                    add(action="add_value", code=code, value=r.xl_desc,
                        description=f"{label}: add '{r.xl_desc}' as {code}",
                        blocked=f"Code {code} is already used by '{by_code[code][1]}' in {cls.name}.", **common)
                elif norm(r.xl_desc) in existing_desc:
                    add(action="add_value", code=code, value=r.xl_desc,
                        description=f"{label}: add '{r.xl_desc}' as {code}",
                        blocked=f"'{r.xl_desc}' already exists in {cls.name} under code {existing_desc[norm(r.xl_desc)]}.",
                        **common)
                else:
                    add(action="add_value", code=code, value=r.xl_desc, default_checked=True,
                        description=f"{label}: add '{r.xl_desc}' as {code} in {cls.name}", **common)
                continue
            cur = by_id.get(r.value_id)
            if cur is None and r.status == CODE_DIFF and r.value_id:
                # The PDM value is valid, but this class does not carry it yet.
                # Add the PDM-backed value using the Excel code; retain the PDM name.
                new_code = (r.xl_code or "").strip()
                if not new_code:
                    add(action="info", description=f"{label}: '{r.pdm_desc}' has no Excel code",
                        blocked="An empty Excel code cannot be applied.", **common)
                elif new_code in by_code:
                    add(action="info", description=f"{label}: add '{r.pdm_desc}' as {new_code}",
                        blocked=f"Code {new_code} is already used by '{by_code[new_code][1]}' in {cls.name}.",
                        **common)
                else:
                    add(action="add_value", value_id=r.value_id, code=new_code, value=r.pdm_desc or r.xl_desc,
                        default_checked=True,
                        description=f"{label}: add missing PDM value '{r.pdm_desc or r.xl_desc}' as {new_code} in {cls.name}",
                        **common)
                continue
            cur_code = cur[0] if cur else (r.pdm_code if r.pdm_code in by_code else "")
            if cur is None and (not cur_code or cur_code not in by_code):
                add(action="info", description=f"{label}: '{r.pdm_desc}' ({r.pdm_code}) differs from Excel",
                    blocked=f"The value is not in class {cls.name}.", **common)
                continue
            if r.status == DESC_DIFF:
                add(action="set_value_name", old_code=cur_code, code=cur_code, value=r.xl_desc,
                    is_difference=True, default_checked=overwrite,
                    description=f"{label} [{cur_code}]: rename '{by_code[cur_code][1]}' -> '{r.xl_desc}' in {cls.name}",
                    **common)

            # Description differences take precedence in the comparison status, but a
            # row can also carry a real code difference. Plan that independently so a
            # Merge can safely fill a blank Class Creation code without renaming data.
            new = (r.xl_code or "").strip()
            current_code = (cur[0] if cur else cur_code) or ""
            if new and new != current_code:
                clash = new in by_code and new != current_code
                add(action="set_value_code", old_code=current_code, value_id=r.value_id,
                    code=new, value=r.xl_desc, is_difference=True,
                    default_checked=(overwrite or mode == MERGE) and not clash,
                    description=f"{label} '{by_code.get(current_code, (None, r.class_desc or r.pdm_desc))[1]}': "
                    f"change order code {current_code or '(blank)'} -> {new} in {cls.name}"
                    " (changes how article codes decode)",
                    blocked=f"Code {new} is already used by another value in {cls.name}." if clash else "",
                    **common)
    return plan


def apply_changes(
    snapshot,
    class_service,
    plan: list[PlannedChange],
    approved_ids: set[int],
    on_progress: Callable[[int, int, str], None] | None = None,
) -> ApplyResult:
    """Apply only the approved, unblocked changes. Re-checks each against the live class state.

    Order Code resolution is re-validated here against the live snapshot: a property PDM resolves
    by Order Code is populated from PDM and is never changed from an Excel sheet."""
    result = ApplyResult()
    ordered = sorted((c for c in plan if c.id in approved_ids and not c.blocked and c.action != "info"),
                     key=lambda c: 0 if c.action == "add_property" else 1)
    total = len(ordered)
    if on_progress:
        on_progress(0, total, "Preparing Class Creation updates...")
    order_code_ids = order_code_property_ids(resolve_properties(snapshot))
    if on_progress:
        on_progress(0, total, "Applying approved changes...")
    for index, c in enumerate(ordered, start=1):
        a = None
        cls = next((k for k in snapshot.engineering.classes if k.id == c.class_id), None)
        if cls is None:
            result.skipped.append((c.description, "class no longer exists"))
            if on_progress:
                on_progress(index, total, c.description)
            continue
        if class_naming.class_kind(cls.name) in _NON_ATTRIBUTE_KINDS:
            result.skipped.append((c.description, "Option/Visual classes are not changed"))
            if on_progress:
                on_progress(index, total, c.description)
            continue
        if not _is_attribute_property(snapshot, c.property_id):
            result.skipped.append((c.description, "not an Attribute property"))
            if on_progress:
                on_progress(index, total, c.description)
            continue
        if str(c.property_id) in order_code_ids:
            result.skipped.append((c.description, "resolved by Order Code - populated from PDM"))
            if on_progress:
                on_progress(index, total, c.description)
            continue
        a = _assignment(cls, c.property_id)
        if c.action == "add_property":
            if a is not None:
                result.skipped.append((c.description, "already in class"))
            else:
                class_service.assign_property(snapshot, c.class_id, c.property_id, c.property_name)
                result.applied.append(c.description)
            if on_progress:
                on_progress(index, total, c.description)
            continue
        if a is None:
            result.skipped.append((c.description, "property not in class"))
            if on_progress:
                on_progress(index, total, c.description)
            continue
        codes = {v.code: v for v in a.values}
        if c.action == "add_value":
            if c.code in codes or any(norm(v.value) == norm(c.value) for v in a.values):
                result.skipped.append((c.description, "value or code already present"))
            else:
                class_service.add_value(
                    snapshot, c.class_id, c.property_id, c.code, c.value,
                    source="comparison", value_id=c.value_id,
                )
                result.applied.append(c.description)
        elif c.action == "set_value_name":
            if c.old_code in codes and class_service.set_value_name(
                    snapshot, c.class_id, c.property_id, c.old_code, c.value):
                codes[c.old_code].source = "comparison"
                result.applied.append(c.description)
            else:
                result.skipped.append((c.description, "value no longer in class"))
        elif c.action == "set_value_code":
            if c.value_id:
                updated = class_service.set_value_code_by_value_id(
                    snapshot, c.class_id, c.property_id, c.value_id, c.code)
            else:
                updated = c.old_code in codes and class_service.set_value_code(
                    snapshot, c.class_id, c.property_id, c.old_code, c.code)
            if updated:
                target = next(
                    (v for v in a.values
                     if (c.value_id and str(v.value_id) == str(c.value_id))
                     or (not c.value_id and v.code == c.code)),
                    None,
                )
                if target is not None:
                    target.source = "comparison"
                result.applied.append(c.description)
            else:
                result.skipped.append((c.description, "value missing or new code already in use"))
        if on_progress:
            on_progress(index, total, c.description)
    if on_progress:
        on_progress(total, total, "Finishing Class Creation updates...")
    return result
