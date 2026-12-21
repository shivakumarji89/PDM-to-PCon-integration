"""Form definitions and builders for creating design elements from user input (Qt-free, unit-testable).

``action_fields(kind, design)`` describes the inputs of each action kind; ``build_action(design, kind, values)``
performs the creation through the ``OapDesign`` builders (so id rules, collisions and references are enforced
there) and returns the new ``Action``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from models.oap_studio.design import (ACTION_PREFIX, BUILTIN_OBJECTS, STATE_RESTRICTIONS, VIEW_TYPES, Action, ActionKind,
                                      DesignError, ImageSize, Interactor, OapDesign, PropEditClass, PropEditProp,
                                      SymbolSize, SymbolType, TILE_SIZES)
from services.oap_studio.naming import normalize_suffix, suggest_suffix


@dataclass
class FieldSpec:
    key: str
    label: str
    kind: str = "text"                           # text | combo | multiline
    default: object = ""
    options: Sequence[tuple[str, object]] = ()
    required: bool = False
    help: str = ""


ACTION_KIND_LABELS = {
    ActionKind.NO_ACTION: "No action", ActionKind.PROP_CHANGE: "Property change",
    ActionKind.PROP_EDIT: "Property editor", ActionKind.CREATE_OBJ: "Create object",
    ActionKind.SHOW_MEDIA: "Show media", ActionKind.ACTION_CHOICE: "Choice list",
    ActionKind.METHOD_CALL: "Method call", ActionKind.MESSAGE: "Message",
    ActionKind.DIM_CHANGE: "Dimension change", ActionKind.DELETE_OBJ: "Delete object",
    ActionKind.SELECT_OBJ: "Select object",
}


def object_options(design: OapDesign) -> list[tuple[str, object]]:
    """``(label, name)`` of every usable object; ``name`` is the id without the ``OB_`` prefix."""
    names = [oid for oid in BUILTIN_OBJECTS] + sorted(design.objects)
    return [(f"{oid[3:]}" + (f"  ({BUILTIN_OBJECTS[oid]})" if oid in BUILTIN_OBJECTS else "  (method call)"), oid[3:])
            for oid in names]


def method_call_action_options(design: OapDesign) -> list[tuple[str, object]]:
    return [(a.id, a.id) for a in sorted(design.actions.values(), key=lambda a: a.id) if a.kind is ActionKind.METHOD_CALL]


def _name(kind: ActionKind) -> FieldSpec:
    prefix = f"AC_{ACTION_PREFIX[kind]}_"
    return FieldSpec("name", f"Name (ID suffix; {prefix} is automatic)",
                     default=suggest_suffix(kind.value), required=True,
                     help=f"Editable suffix. The application adds the required {prefix} prefix.")


def action_fields(kind: ActionKind, design: OapDesign) -> list[FieldSpec]:
    objs = object_options(design)
    cond = FieldSpec("condition", "Condition", help="OFML expression; empty = always.")
    obj = FieldSpec("object", "Object", "combo", "self", objs)
    if kind is ActionKind.NO_ACTION:
        return [_name(kind), cond]
    if kind is ActionKind.PROP_CHANGE:
        return [_name(kind), FieldSpec("property", "Property", required=True),
                FieldSpec("value", "Value", required=True, help="Literal or OFML expression, e.g. @Blue."), obj, cond]
    if kind is ActionKind.PROP_EDIT:
        return [_name(kind), FieldSpec("title", "Dialog title (TXT_ suffix)", default=suggest_suffix("text"), required=True, help="TXT_ is added automatically."),
                FieldSpec("props", "Properties (one per line)", "multiline"),
                FieldSpec("classes", "Property classes (one per line)", "multiline"),
                FieldSpec("state", "State restriction", "combo", "None", [(s, s) for s in STATE_RESTRICTIONS]), obj, cond]
    if kind is ActionKind.CREATE_OBJ:
        return [_name(kind), FieldSpec("parent", "Parent object", "combo", "parent", objs),
                FieldSpec("mode", "Article specification", "combo", "Explicit", [("Explicit", "Explicit"), ("Self", "Self")]),
                FieldSpec("package", "Package"), FieldSpec("article", "Article"), FieldSpec("var_code", "Variant code"),
                FieldSpec("arg1", "Position argument 1"), FieldSpec("arg2", "Position argument 2"),
                FieldSpec("arg3", "Position argument 3"), cond]
    if kind is ActionKind.SHOW_MEDIA:
        return [_name(kind), FieldSpec("media_type", "Media type", "combo", "YouTube", [("YouTube", "YouTube"), ("PIM", "PIM")]),
                FieldSpec("media", "Media id / URL", required=True), FieldSpec("language", "Language"), cond]
    if kind is ActionKind.DIM_CHANGE:
        return [_name(kind), FieldSpec("dimension", "Dimension", "combo", "X", [(d, d) for d in ("X", "Y", "Z")]),
                FieldSpec("property", "Property", required=True), FieldSpec("multiplier", "Multiplier", default="0.001", required=True),
                FieldSpec("precision", "Precision", default="0.001", required=True), cond]
    if kind is ActionKind.MESSAGE:
        return [_name(kind), FieldSpec("arg_type", "Message from", "combo", "Text", [("Fixed text", "Text"), ("Method call", "Method")]),
                FieldSpec("text", "Text name (for fixed text)"),
                FieldSpec("method", "Method call action (for method)", "combo", "", [("", "")] + method_call_action_options(design)),
                cond]
    if kind is ActionKind.DELETE_OBJ:
        return [_name(kind), FieldSpec("object", "Object to delete", "combo", "self", objs), cond]
    if kind is ActionKind.SELECT_OBJ:
        return [_name(kind), FieldSpec("object", "Object to select", "combo", "parent", objs), cond]
    if kind is ActionKind.ACTION_CHOICE:
        return [_name(kind), FieldSpec("title", "Title (TXT_ suffix)", default=suggest_suffix("text"), help="TXT_ is added automatically."),
                FieldSpec("view_type", "View type", "combo", "", [("Automatic", "")] + [(v, v) for v in VIEW_TYPES]), cond]
    if kind is ActionKind.METHOD_CALL:
        return [FieldSpec("context", "OFML class", required=True, help="Fully qualified, e.g. ::hmx::series::Class"),
                FieldSpec("method", "Method", required=True),
                FieldSpec("arguments", "Arguments (comma separated)"),
                FieldSpec("call_type", "Call type", "combo", "Instance", [("Instance", "Instance"), ("Class", "Class")]),
                obj, FieldSpec("basename", "Group name", help="Defaults to the last class segment.")]
    raise DesignError(f"unsupported action kind {kind}")


def _lines(text: str) -> list[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def build_action(design: OapDesign, kind: ActionKind, v: dict) -> Action:
    # Accept either an editable suffix or a full prefixed ID pasted by the user.
    v = dict(v)
    try:
        if "name" in v:
            v["name"] = normalize_suffix(v["name"], f"AC_{ACTION_PREFIX[kind]}_")
        for key in ("title", "text"):
            if v.get(key):
                v[key] = normalize_suffix(v[key], "TXT_")
    except ValueError as exc:
        raise DesignError(str(exc)) from exc
    cond = v.get("condition", "")
    if kind is ActionKind.NO_ACTION:
        return design.add_no_action(v["name"], cond)
    if kind is ActionKind.PROP_CHANGE:
        return design.add_prop_change(v["name"], v["property"], v["value"], objects=(v["object"],), condition=cond)
    if kind is ActionKind.PROP_EDIT:
        state = v.get("state", "None")
        props = [PropEditProp(p, "", state) for p in _lines(v.get("props", ""))]
        classes = [PropEditClass(c, "", state) for c in _lines(v.get("classes", ""))]
        if not props and not classes:
            raise DesignError("A property editor needs at least one property or property class.")
        return design.add_prop_edit(v["name"], v["title"], props, classes, state_restr=state,
                                    objects=(v["object"],), condition=cond)
    if kind is ActionKind.CREATE_OBJ:
        return design.add_create_obj(v["name"], v["parent"], art_spec_mode=v["mode"], package=v.get("package", ""),
                                     article=v.get("article", ""), var_code=v.get("var_code", ""),
                                     arg1=v.get("arg1", ""), arg2=v.get("arg2", ""), arg3=v.get("arg3", ""), condition=cond)
    if kind is ActionKind.SHOW_MEDIA:
        return design.add_show_media(v["name"], v["media_type"], v["media"], v.get("language", ""), cond)
    if kind is ActionKind.DIM_CHANGE:
        return design.add_dim_change(v["name"], v["dimension"], v["property"], v["multiplier"], v["precision"], cond)
    if kind is ActionKind.MESSAGE:
        if v["arg_type"] == "Text":
            if not v.get("text"):
                raise DesignError("Enter the text name for a fixed message.")
            msg = design.add_message(v["name"], "Text", design.add_text(v["text"]))
        else:
            if not v.get("method"):
                raise DesignError("Choose the method call action that produces the message.")
            msg = design.add_message(v["name"], "Method", v["method"])
        return design.add_message_action(v["name"], msg, cond)
    if kind is ActionKind.DELETE_OBJ:
        return design.add_delete_obj(v["name"], [v["object"]], cond)
    if kind is ActionKind.SELECT_OBJ:
        return design.add_select_obj(v["name"], v["object"], cond)
    if kind is ActionKind.ACTION_CHOICE:
        choice = design.add_choice(v["name"], v.get("title") or None, view_type=v.get("view_type", ""), condition=cond)
        return design.actions[design.choice_action_id(choice)]
    if kind is ActionKind.METHOD_CALL:
        args = [a.strip() for a in v.get("arguments", "").split(",") if a.strip()]
        ref = design.method_call(v["context"], v["method"], args, obj=v["object"], basename=v.get("basename") or None,
                                 call_type=v["call_type"])
        return design.actions[ref.action_id]
    raise DesignError(f"unsupported action kind {kind}")


def build_interactor(design: OapDesign, name: str, symbol: str, size: str, condition: str = "",
                     actions: Sequence[str] = ()) -> Interactor:
    return design.add_interactor(name, SymbolType(symbol), SymbolSize(size), list(actions), condition)


def build_image_set(design: OapDesign, name: str, size_name: str, width: str, height: str, languages: Sequence[str],
                    dprs: Sequence[int]) -> str:
    if size_name == "custom":
        try:
            size = ImageSize.custom(int(width), int(height))
        except ValueError as exc:
            raise DesignError("Custom images need an integer width and height.") from exc
        if size.width <= 0 or size.height <= 0:
            raise DesignError("Custom image width and height must be positive.")
    else:
        size = ImageSize(size_name)
    if 1 not in dprs or 2 not in dprs:
        raise DesignError("The specification requires image files for DPR 1 and DPR 2.")
    return design.add_image_set(name, size, tuple(languages) or ("",), tuple(sorted(set(dprs))))


IMAGE_SIZES = [("tile_small (50x50)", "tile_small"), ("tile_medium (100x100)", "tile_medium"),
               ("tile_large (200x200)", "tile_large"), ("list_default (50x18)", "list_default"), ("custom", "custom")]


#: The standard interaction scaffold provisioned for every OAP type: (suffix, symbol, size).
STANDARD_INTERACTORS = (
    ("ADD", SymbolType.ADD, SymbolSize.LARGE),
    ("DELETE", SymbolType.DELETE, SymbolSize.SMALL),
    ("EDIT", SymbolType.EDIT, SymbolSize.SMALL),
    ("MATERIAL", SymbolType.MATERIAL, SymbolSize.MEDIUM),
)


def type_suffix(type_name: str) -> str:
    """The upper-case identifier segment the provisioner derives from an OAP type name."""
    raw = type_name[4:] if type_name.upper().startswith("OAP_") else type_name
    return normalize_suffix(raw).upper()


def standard_type_ids(type_name: str) -> dict[str, tuple[str, str]]:
    """``suffix -> (interactor id, action id)`` of the standard scaffold of ``type_name``.

    Single source of the standard ID rules: the session provisioner and the Source inventory both use it,
    so "missing standard record" can never disagree with what provisioning would create."""
    suffix = type_suffix(type_name)
    actions = {"ADD": f"AC_CO_{suffix}_ADD", "DELETE": f"AC_DL_{suffix}_DELETE",
               "EDIT": f"AC_NA_{suffix}_EDIT", "MATERIAL": f"AC_choice_{suffix}_MATERIAL"}
    return {key: ("IA_" + normalize_suffix(f"{suffix}_{key}", "IA_"), actions[key])
            for key, _symbol, _size in STANDARD_INTERACTORS}
