"""Schema validation of generated rows and cross-table reference integrity.

Everything here reads rows (tuples) only; it never changes them. Issues name table, 1-based row (position in
the generated table) and field. Where the reference tool is more lenient than the specification the check is
deliberately strict (inventory sections 2 and 4); each such check cites the spec or the observed behaviour.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Mapping, Sequence

from models.oap_studio.design import (ActionKind, DIM_DIMENSIONS, INTERACTIVE_KINDS, KINDS_WITHOUT_OBJECTS,
                                      KINDS_WITHOUT_PARAMETER, MEDIA_TYPES, MESSAGE_ARG_TYPES, OBJECT_CATEGORIES,
                                      OFFSET_TYPES, SINGLE_ACTION_KINDS, STATE_RESTRICTIONS, SymbolSize, SymbolType,
                                      VAR_TYPES, VIEW_TYPES, TILE_SIZES)
from services.oap_studio.oap_tables.errors import IssueSeverity, TableIssue
from services.oap_studio.oap_tables.schema import SCHEMAS

Rows = Mapping[str, Sequence[tuple[str, ...]]]

_DOMAINS: dict[tuple[str, str], tuple[str, ...]] = {
    ("article2type", "VarType"): VAR_TYPES, ("metatype2type", "VarType"): VAR_TYPES,
    ("symboldisplay", "OffsetType"): OFFSET_TYPES,
    ("action", "Type"): tuple(k.value for k in ActionKind),
    ("actionchoice", "ViewType"): VIEW_TYPES,
    ("message", "ArgType"): MESSAGE_ARG_TYPES,
    ("object", "Category"): OBJECT_CATEGORIES,
    ("propeditprops", "StateRestr"): STATE_RESTRICTIONS, ("propeditclasses", "StateRestr"): STATE_RESTRICTIONS,
    ("methodcall", "Type"): ("Instance", "Class"),
    ("extmedia", "Type"): MEDIA_TYPES,
    ("dimchange", "Dimension"): DIM_DIMENSIONS,
    ("createobj", "ArtSpecMode"): ("Explicit", "Self"),
    ("interactor", "SymbolType"): tuple(t.value for t in SymbolType),
    ("interactor", "SymbolSize"): tuple(s.value for s in SymbolSize),
    ("version", "FormatVersion"): ("1.6",),
}


def _issue(code, table, message, row=None, field="", value="", severity=IssueSeverity.ERROR) -> TableIssue:
    return TableIssue(code, severity, table, message, row, field, value)


def _ids(rows: Sequence[tuple[str, ...]], col: int = 0) -> set[str]:
    return {r[col].strip() for r in rows}


def _split(value: str) -> list[str]:
    return [p.strip() for p in value.split(",") if p.strip()] if value else []


# ---------------------------------------------------------------------------------------------------
# per table schema checks


def validate_schema(rows: Rows) -> list[TableIssue]:
    issues: list[TableIssue] = []
    for stem, schema in SCHEMAS.items():
        table_rows = rows.get(stem, ())
        seen: dict[tuple[str, ...], int] = {}
        for n, row in enumerate(table_rows, 1):
            if len(row) != len(schema.columns):
                issues.append(_issue("OAP-ROW-WIDTH", schema.name, f"expected {len(schema.columns)} fields, found {len(row)}", n))
                continue
            if row[0].startswith("#"):
                issues.append(_issue("OAP-CSV-COMMENT", schema.name, "first field starts with '#', the row would read as a comment",
                                     n, schema.columns[0].name, row[0]))
            for value, col in zip(row, schema.columns):
                if "\n" in value or "\r" in value:
                    issues.append(_issue("OAP-FIELD-NEWLINE", schema.name, "line breaks are not allowed in a field", n, col.name, value))
                if value == "" and col.must_have_value:
                    issues.append(_issue("OAP-FIELD-EMPTY", schema.name, f"{col.role} field must not be empty", n, col.name))
                    continue
                if value != value.strip() and col.role == "key":
                    issues.append(_issue("OAP-FIELD-SPACE", schema.name, "leading/trailing blanks are trimmed by the reader", n, col.name, value))
                if col.etype.startswith("string "):
                    limit = int(col.etype.split()[1])
                    if len(value) > limit:
                        issues.append(_issue("OAP-FIELD-LENGTH", schema.name, f"at most {limit} characters, found {len(value)}", n, col.name, value))
                if col.etype in ("uint8", "uint16") and value and not value.isdigit():
                    issues.append(_issue("OAP-FIELD-INT", schema.name, f"{col.etype} expected", n, col.name, value))
                domain = _DOMAINS.get((stem, col.name))
                if domain is not None and value and value not in domain:
                    issues.append(_issue("OAP-FIELD-DOMAIN", schema.name, f"{value!r} is not one of {', '.join(domain)}", n, col.name, value))
            key = tuple(row[i].strip() for i in schema.unique_on)
            if key in seen:
                issues.append(_issue("OAP-KEY-DUP", schema.name, f"duplicate key {key} (first at row {seen[key]})", n,
                                     schema.columns[schema.unique_on[0]].name, row[schema.unique_on[0]]))
            else:
                seen[key] = n
    # table specific rules
    for stem in ("article2type", "metatype2type"):
        schema = SCHEMAS[stem]
        for n, row in enumerate(rows.get(stem, ()), 1):
            if len(row) == 6 and row[3] == "None" and row[4]:
                issues.append(_issue("OAP-VAR-NONE-TEXT", schema.name, "a variant text requires VarType PVC or Expr (reference tool: InvalidTypeMapping)",
                                     n, "Variant", row[4]))
    for n, row in enumerate(rows.get("propedit2", ()), 1):
        if len(row) == 4 and not row[2] and not row[3]:
            issues.append(_issue("OAP-PE-EMPTY", "PropEdit2", "Properties and Classes are both empty; at least one is required (spec 4.8.3)", n, "Properties"))
    for n, row in enumerate(rows.get("createobj", ()), 1):
        if len(row) == 10 and row[2] == "Explicit" and (not row[3] or not row[4]):
            issues.append(_issue("OAP-CO-EXPLICIT", "CreateObj", "mode Explicit needs Package and Article (spec 4.8.5)", n, "Package" if not row[3] else "Article"))
    return issues


# ---------------------------------------------------------------------------------------------------
# reference integrity


def validate_integrity(rows: Rows) -> list[TableIssue]:
    issues: list[TableIssue] = []
    ids = {stem: _ids(rows.get(stem, ())) for stem in SCHEMAS}
    text_ids = ids["text"]
    image_ids = ids["image"]
    action_rows = {r[0].strip(): r for r in rows.get("action", ()) if len(r) == 5}

    def ref(stem_from, n, column, value, target_ids, target_name):
        if value and value not in target_ids:
            if target_name == "Text":
                # spec 4.8.1: a text that cannot be determined is tolerated (dialog without title / option text);
                # RemoveUnknown deliberately creates no placeholder rows, so this is a warning, not an error
                issues.append(_issue("OAP-TEXT-NOROW", SCHEMAS[stem_from].name, f"{value!r} has no row in Text for any language",
                                     n, column, value, IssueSeverity.WARNING))
            else:
                issues.append(_issue("OAP-REF-MISSING", SCHEMAS[stem_from].name, f"{value!r} does not exist in {target_name}", n, column, value))

    for n, r in enumerate(rows.get("article2type", ()), 1):
        if len(r) == 6:
            ref("article2type", n, "TypeID", r[5], ids["type"], "Type")
    for n, r in enumerate(rows.get("metatype2type", ()), 1):
        if len(r) == 6:
            ref("metatype2type", n, "TypeID", r[5], ids["type"], "Type")
    for n, r in enumerate(rows.get("type", ()), 1):
        for ia in _split(r[5]) if len(r) == 6 else ():
            ref("type", n, "Interactors", ia, ids["interactor"], "Interactor")
    for n, r in enumerate(rows.get("interactor", ()), 1):
        if len(r) != 6:
            continue
        actions = _split(r[3])
        if not actions:
            issues.append(_issue("OAP-IA-NOACTION", "Interactor", "an interactor needs at least one action (spec 4.6; the reference tool accepts it)", n, "Actions", r[0]))
        for a in actions:
            ref("interactor", n, "Actions", a, ids["action"], "Action")
        issues.extend(_action_list_rules(n, r, [action_rows[a] for a in actions if a in action_rows]))
    for n, r in enumerate(rows.get("symboldisplay", ()), 1):
        if len(r) != 7:
            continue
        ref("symboldisplay", n, "Interactor", r[0], ids["interactor"], "Interactor")
        if r[2] == "Tripel":
            ref("symboldisplay", n, "Offset", r[3], ids["numtripel"], "NumTripel")
        ref("symboldisplay", n, "Direction", r[4], ids["numtripel"], "NumTripel")
        ref("symboldisplay", n, "OrientationX", r[6], ids["numtripel"], "NumTripel")
    param_target = {"ActionChoice": "actionchoice", "PropChange": "propchange", "PropEdit2": "propedit2",
                    "DimChange": "dimchange", "CreateObj": "createobj", "MethodCall": "methodcall",
                    "Message": "message", "ShowMedia": "extmedia"}
    for n, r in enumerate(rows.get("action", ()), 1):
        if len(r) != 5:
            continue
        kind = r[2]
        if kind in param_target:
            if not r[3]:
                issues.append(_issue("OAP-ACTION-NOPARAM", "Action", f"action type {kind} needs a parameter id", n, "Parameter", r[0]))
            else:
                ref("action", n, "Parameter", r[3], ids[param_target[kind]], SCHEMAS[param_target[kind]].name)
        elif kind in {k.value for k in KINDS_WITHOUT_PARAMETER} and r[3]:
            issues.append(_issue("OAP-ACTION-PARAM", "Action", f"action type {kind} has no parameter table", n, "Parameter", r[3], IssueSeverity.WARNING))
        if kind in {k.value for k in KINDS_WITHOUT_OBJECTS} and r[4]:
            issues.append(_issue("OAP-ACTION-OBJECTS", "Action", f"the Objects field has no meaning for action type {kind}", n, "Objects", r[4], IssueSeverity.WARNING))
        if kind in (ActionKind.PROP_CHANGE.value, ActionKind.PROP_EDIT.value, ActionKind.METHOD_CALL.value,
                    ActionKind.DELETE_OBJ.value, ActionKind.SELECT_OBJ.value) and not r[4]:
            issues.append(_issue("OAP-ACTION-NOOBJECT", "Action", f"action type {kind} needs target objects", n, "Objects", r[0]))
        for o in _split(r[4]):
            ref("action", n, "Objects", o, ids["object"], "Object")
    for n, r in enumerate(rows.get("actionchoice", ()), 1):
        if len(r) == 5:
            ref("actionchoice", n, "Title", r[1], text_ids, "Text")
            ref("actionchoice", n, "ListID", r[4], ids["actionlist"], "ActionList")
            if r[2] == "Tile" and r[3] not in TILE_SIZES:
                issues.append(_issue("OAP-FIELD-DOMAIN", "ActionChoice", f"view type Tile needs an Argument of {', '.join(TILE_SIZES)}", n, "Argument", r[3]))
    for n, r in enumerate(rows.get("actionlist", ()), 1):
        if len(r) == 6:
            for a in _split(r[3]):
                ref("actionlist", n, "Actions", a, ids["action"], "Action")
            ref("actionlist", n, "TextID", r[4], text_ids, "Text")
            ref("actionlist", n, "ImageID", r[5], image_ids, "Image")
            if not r[4] and not r[5]:
                issues.append(_issue("OAP-LIST-ITEM-INVISIBLE", "ActionList", "an option without text and image is not displayed (spec 4.8.1)", n, "TextID", r[0], IssueSeverity.WARNING))
    for n, r in enumerate(rows.get("propedit2", ()), 1):
        if len(r) == 4:
            ref("propedit2", n, "Title", r[1], text_ids, "Text")
            ref("propedit2", n, "Properties", r[2], ids["propeditprops"], "PropEditProps")
            ref("propedit2", n, "Classes", r[3], ids["propeditclasses"], "PropEditClasses")
    for n, r in enumerate(rows.get("message", ()), 1):
        if len(r) == 3:
            if r[1] == "Text":
                ref("message", n, "Argument", r[2], text_ids, "Text")
            elif r[1] == "Method":
                target = action_rows.get(r[2])
                if target is None:
                    issues.append(_issue("OAP-REF-MISSING", "Message", f"{r[2]!r} does not exist in Action", n, "Argument", r[2]))
                elif target[2] != ActionKind.METHOD_CALL.value:
                    issues.append(_issue("OAP-MSG-NOTCALL", "Message", "a Method message must reference an action of type MethodCall", n, "Argument", r[2]))
    for n, r in enumerate(rows.get("createobj", ()), 1):
        if len(r) == 10:
            ref("createobj", n, "Parent", r[1], ids["object"], "Object")
            if r[6] == "DataDefined":
                ref("createobj", n, "PosRotArg1", r[7], ids["object"], "Object")
    for n, r in enumerate(rows.get("object", ()), 1):
        if len(r) == 5 and r[1] == "MethodCall":
            target = action_rows.get(r[2])
            if target is None or target[2] != ActionKind.METHOD_CALL.value:
                issues.append(_issue("OAP-OBJ-NOTCALL", "Object", "a MethodCall object needs Argument1 = id of a MethodCall action", n, "Argument1", r[2]))
    issues.extend(_choice_cycles(rows))
    return issues


def _action_list_rules(n: int, interactor_row, actions: list[tuple[str, ...]]) -> list[TableIssue]:
    issues: list[TableIssue] = []
    kinds = [a[2] for a in actions]
    interactive = [k for k in kinds if k in {x.value for x in INTERACTIVE_KINDS}]
    if len(interactive) > 1:
        issues.append(_issue("OAP-IA-INTERACTIVE", "Interactor", "more than one action with user interaction in one list (spec 4.7); "
                             "the reference tool fails with an empty choice list or accepts it", n, "Actions", interactor_row[3]))
    for single in {k.value for k in SINGLE_ACTION_KINDS}:
        if single in kinds and len(kinds) > 1:
            issues.append(_issue("OAP-IA-SINGLE", "Interactor", f"action type {single} must be the only action in the list (spec 4.7)", n, "Actions", interactor_row[3]))
    if ActionKind.PROP_EDIT.value in kinds and kinds[-1] != ActionKind.PROP_EDIT.value:
        issues.append(_issue("OAP-IA-PROPEDIT-LAST", "Interactor", "PropEdit2 must be the last action of the list (spec 4.7)", n, "Actions", interactor_row[3]))
    if ActionKind.SELECT_OBJ.value in kinds and kinds[-1] != ActionKind.SELECT_OBJ.value:
        issues.append(_issue("OAP-IA-SELECT-LAST", "Interactor", "SelectObj should be the last action of the list (spec 4.7)", n, "Actions", interactor_row[3], IssueSeverity.WARNING))
    if ActionKind.MESSAGE.value in kinds and interactor_row[4] != SymbolType.ATTENTION.value:
        issues.append(_issue("OAP-IA-MESSAGE-SYMBOL", "Interactor", "Message actions are only allowed for symbol type Attention (spec 4.7)", n, "SymbolType", interactor_row[4]))
    if ActionKind.DIM_CHANGE.value in kinds and not (interactor_row[4] == SymbolType.START_DIM_CHANGE.value or interactor_row[4].startswith("ChangeDim")):
        issues.append(_issue("OAP-IA-DIM-SYMBOL", "Interactor", "DimChange needs symbol type StartDimChange or ChangeDim* (spec 4.6)", n, "SymbolType", interactor_row[4]))
    return issues


def _choice_cycles(rows: Rows) -> list[TableIssue]:
    """Nested ActionChoice actions must not form a cycle (ACH -> list -> action -> ACH ...)."""
    action_param = {r[0].strip(): r[3].strip() for r in rows.get("action", ()) if len(r) == 5 and r[2] == "ActionChoice"}
    list_of = {r[0].strip(): r[4].strip() for r in rows.get("actionchoice", ()) if len(r) == 5}
    items: dict[str, list[str]] = defaultdict(list)
    for r in rows.get("actionlist", ()):
        if len(r) == 6:
            items[r[0].strip()].extend(_split(r[3]))
    graph = {ach: [action_param[a] for a in items.get(lst, []) if a in action_param] for ach, lst in list_of.items()}
    issues: list[TableIssue] = []
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> None:
        state[node] = 1
        for nxt in graph.get(node, ()):
            if state.get(nxt) == 1:
                issues.append(_issue("OAP-CHOICE-CYCLE", "ActionChoice", f"nested choices form a cycle: {' -> '.join(path + [node, nxt])}", None, "ID", nxt))
            elif nxt not in state:
                visit(nxt, path + [node])
        state[node] = 2

    for node in graph:
        if node not in state:
            visit(node, [])
    return issues


def validate_all(rows: Rows) -> list[TableIssue]:
    return validate_schema(rows) + validate_integrity(rows)
