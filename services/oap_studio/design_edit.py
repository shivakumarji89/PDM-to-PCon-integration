"""Editing operations on an ``OapDesign`` that the UI needs beyond the ``add_*`` builders: reference queries,
guarded removal, re-ordering and in-place changes. Every removal refuses (``DesignError``) while something
still points at the element, so a design never gets dangling references through the editor."""
from __future__ import annotations

from dataclasses import replace

from models.oap_studio.design import (Action, ActionKind, DesignError, Interactor, OapDesign, SymbolDisplay,
                                      PropEditProp, PropEditClass, DimChangeEntry)

#: action kind -> (registry name, allocator table) of its parameter row
_PARAM = {
    ActionKind.PROP_CHANGE: ("propchanges", "propchange"), ActionKind.PROP_EDIT: ("propedits", "propedit"),
    ActionKind.CREATE_OBJ: ("createobjs", "createobj"), ActionKind.SHOW_MEDIA: ("extmedia", "extmedia"),
    ActionKind.DIM_CHANGE: ("dimchanges", "dimchange"), ActionKind.MESSAGE: ("messages", "message"),
    ActionKind.ACTION_CHOICE: ("choices", "actionchoice"), ActionKind.METHOD_CALL: ("methodcalls", ""),
}


LIFECYCLE_VALUES = frozenset({"standard", "project-specific", "customized"})


def lifecycle_key(table: str, record_id: str) -> str:
    return f"{table}:{record_id}"


def record_lifecycle(design: OapDesign, table: str, record_id: str) -> str:
    return design.record_lifecycle.get(lifecycle_key(table, record_id), "project-specific")


def set_record_lifecycle(design: OapDesign, table: str, record_id: str, lifecycle: str) -> None:
    if lifecycle not in LIFECYCLE_VALUES:
        raise DesignError(f"record lifecycle must be one of {', '.join(sorted(LIFECYCLE_VALUES))}")
    if not table or not record_id:
        raise DesignError("A table and record ID are required.")
    design.record_lifecycle[lifecycle_key(table, record_id)] = lifecycle


def mark_customized(design: OapDesign, table: str, record_id: str) -> None:
    """User edits take ownership of a record so later standard refreshes cannot overwrite it."""
    set_record_lifecycle(design, table, record_id, "customized")


def mark_standard(design: OapDesign, table: str, record_id: str) -> None:
    """Provisioner labels a record standard only when the user has not customized it."""
    if record_lifecycle(design, table, record_id) != "customized":
        set_record_lifecycle(design, table, record_id, "standard")


def is_customized(design: OapDesign, table: str, record_id: str) -> bool:
    return record_lifecycle(design, table, record_id) == "customized"


def reference_map(design: OapDesign) -> dict[str, set[str]]:
    """``element id -> {ids/places that refer to it}``."""
    refs: dict[str, set[str]] = {}

    def add(target: str, by: str) -> None:
        if target:
            refs.setdefault(target, set()).add(by)

    for tname, ids in design.type_interactors.items():
        for iid in ids:
            add(iid, f"type:{tname}")
    for ia in design.interactors.values():
        for aid in ia.actions:
            add(aid, ia.id)
        for sd in ia.symbol_displays:
            for ref, triple in ((sd.offset, sd.offset_type == "Tripel"), (sd.direction, True), (sd.orientation_x, True)):
                if triple:
                    add(ref, ia.id)
    for a in design.actions.values():
        add(a.parameter, a.id)
        for o in a.objects:
            add(o, a.id)
    for c in design.choices.values():
        # The choice header owns its generated ActionList row even when the list is
        # empty. Keeping this edge in the canonical inventory makes the ListID
        # relationship visible and prevents child records from appearing orphaned.
        add(c.list_id, c.id)
        add(c.title, c.id)
        for item in c.items:
            add(item.action, c.id)
            add(item.text, c.id)
            add(item.image, c.id)
    for pe in design.propedits.values():
        # PropEdit2 points to two separately serialized child tables.
        add(pe.props_id, pe.id)
        add(pe.classes_id, pe.id)
        add(pe.title, pe.id)
    for m in design.messages.values():
        add(m.argument, m.id)
    for o in design.objects.values():
        add(o.argument1, o.id)
    for co in design.createobjs.values():
        add(co.parent, co.id)
        if co.pos_rot_mode == "DataDefined":
            add(co.arg1, co.id)
    return refs


def references_to(design: OapDesign, element_id: str) -> list[str]:
    return sorted(reference_map(design).get(element_id, ()))


def _guard(design: OapDesign, element_id: str, ignore: set[str] = frozenset()) -> None:
    users = [u for u in references_to(design, element_id) if u not in ignore]
    if users:
        raise DesignError(f"{element_id} is still used by: {', '.join(users)}")


def _release(design: OapDesign, table: str, oap_id: str) -> None:
    if table:
        design.ids.release(table, oap_id)
    lifecycle_table = {"propedit": "propedit2"}.get(table, table)
    design.record_lifecycle.pop(lifecycle_key(lifecycle_table, oap_id), None)


def remove_numtripel(design: OapDesign, nid: str) -> None:
    _guard(design, nid)
    design.numtripels.pop(nid, None)
    _release(design, "numtripel", nid)


def remove_text(design: OapDesign, tid: str) -> None:
    _guard(design, tid)
    design.texts.pop(tid, None)
    _release(design, "text", tid)


def remove_image_set(design: OapDesign, iid: str) -> None:
    _guard(design, iid)
    design.images.pop(iid, None)
    _release(design, "image", iid)


def remove_object(design: OapDesign, oid: str) -> None:
    _guard(design, oid)
    design.objects.pop(oid, None)
    _release(design, "object", oid)


def remove_action(design: OapDesign, aid: str) -> None:
    """Remove an action with its parameter row (and, for a choice, its list). Refused while used."""
    action = design.actions.get(aid)
    if action is None:
        raise DesignError(f"action {aid!r} is not defined")
    _guard(design, aid)
    if action.kind is ActionKind.ACTION_CHOICE:
        choice = design.choices.get(action.parameter)
        if choice is not None:
            design.choices.pop(choice.id)
            _release(design, "actionchoice", choice.id)
            _release(design, "actionlist", choice.list_id)
    elif action.kind in _PARAM and action.kind is not ActionKind.METHOD_CALL:
        registry, table = _PARAM[action.kind]
        shared = any(o is not action and o.parameter == action.parameter for o in design.actions.values())
        if not shared:
            getattr(design, registry).pop(action.parameter, None)
            _release(design, table, action.parameter)
    elif action.kind is ActionKind.METHOD_CALL:
        shared = any(o is not action and o.parameter == action.parameter for o in design.actions.values())
        if not shared:
            design.methodcalls.pop(action.parameter, None)
    design.actions.pop(aid)
    if action.kind is not ActionKind.METHOD_CALL:
        _release(design, "action", aid)


def remove_interactor(design: OapDesign, iid: str) -> None:
    ia = design.interactors.get(iid)
    if ia is None:
        raise DesignError(f"interactor {iid!r} is not defined")
    for tname, ids in design.type_interactors.items():
        if iid in ids:
            raise DesignError(f"{iid} is still assigned to type {tname!r}; unassign it first")
    design.interactors.pop(iid)
    _release(design, "interactor", iid)
    for sd in ia.symbol_displays:
        if sd.offset_type == "Tripel" and sd.offset in design.numtripels and not references_to(design, sd.offset):
            remove_numtripel(design, sd.offset)


def unassign_interactor(design: OapDesign, type_name: str, iid: str) -> None:
    ids = design.type_interactors.get(type_name, [])
    if iid not in ids:
        raise DesignError(f"{iid} is not assigned to type {type_name!r}")
    ids.remove(iid)
    if not ids:
        design.type_interactors.pop(type_name, None)
    mark_customized(design, "type", type_name)


def move_interactor(design: OapDesign, type_name: str, iid: str, delta: int) -> None:
    ids = design.type_interactors.get(type_name, [])
    i = ids.index(iid)
    j = max(0, min(len(ids) - 1, i + delta))
    ids.insert(j, ids.pop(i))
    mark_customized(design, "type", type_name)


def add_action_to_interactor(design: OapDesign, ia: Interactor, action: Action | str) -> None:
    aid = action.id if isinstance(action, Action) else action
    if aid not in design.actions:
        raise DesignError(f"action {aid!r} is not defined")
    if aid in ia.actions:
        raise DesignError(f"{aid} is already an action of {ia.id}")
    ia.actions.append(aid)
    mark_customized(design, "interactor", ia.id)


def remove_action_from_interactor(ia: Interactor, aid: str, design: OapDesign | None = None) -> None:
    if aid not in ia.actions:
        raise DesignError(f"{aid} is not an action of {ia.id}")
    ia.actions.remove(aid)
    if design is not None:
        mark_customized(design, "interactor", ia.id)


def remove_choice_item(design: OapDesign, choice_id: str, index: int) -> None:
    choice = design.choices[choice_id]
    del choice.items[index]
    if not choice.items:
        design.record_lifecycle.pop(lifecycle_key("actionlist", choice.list_id), None)


def set_interactor_condition(ia: Interactor, condition: str, design: OapDesign | None = None) -> None:
    ia.condition = condition
    if design is not None:
        mark_customized(design, "interactor", ia.id)


def set_action_condition(design: OapDesign, aid: str, condition: str) -> None:
    action = design.actions.get(aid)
    if action is None:
        raise DesignError(f"action {aid!r} is not defined")
    action.condition = condition
    mark_customized(design, "action", aid)


def remove_type_references(design: OapDesign, type_name: str) -> None:
    """Called when a type is deleted from the project."""
    design.type_interactors.pop(type_name, None)
    design.record_lifecycle.pop(lifecycle_key("type", type_name), None)


def rename_type_references(design: OapDesign, old: str, new: str) -> None:
    if old in design.type_interactors:
        design.type_interactors[new] = design.type_interactors.pop(old)
    lifecycle = design.record_lifecycle.pop(lifecycle_key("type", old), None)
    if lifecycle is not None:
        design.record_lifecycle[lifecycle_key("type", new)] = lifecycle


def unused_elements(design: OapDesign) -> dict[str, list[str]]:
    """Registered elements nothing refers to (informational; the reference tool writes them anyway)."""
    refs = reference_map(design)
    return {
        "interactors": sorted(i for i in design.interactors if i not in refs),
        "texts": sorted(t for t in design.texts if t not in refs),
        "images": sorted(i for i in design.images if i not in refs),
        "numtripels": sorted(n for n in design.numtripels if n not in refs),
    }



def edit_action_parameter(design: OapDesign, aid: str, values: dict) -> None:
    """Update an existing action's parameter record without changing its identity or references.

    The action and parameter IDs are immutable here. Only fields owned by the selected
    parameter record are changed; the native table engine remains responsible for serialization.
    """
    action = design.actions.get(aid)
    if action is None:
        raise DesignError(f"action {aid!r} is not defined")
    if not action.parameter:
        raise DesignError(f"{aid} has no parameter record to edit")
    v = dict(values)
    parameter_tables = {
        ActionKind.PROP_CHANGE: "propchange", ActionKind.PROP_EDIT: "propedit2",
        ActionKind.CREATE_OBJ: "createobj", ActionKind.SHOW_MEDIA: "extmedia",
        ActionKind.DIM_CHANGE: "dimchange", ActionKind.MESSAGE: "message",
        ActionKind.ACTION_CHOICE: "actionchoice", ActionKind.METHOD_CALL: "methodcall",
    }
    if action.kind is ActionKind.PROP_CHANGE:
        row = design.propchanges[action.parameter]
        design.propchanges[action.parameter] = replace(row, property=v["property"], value=v["value"])
    elif action.kind is ActionKind.CREATE_OBJ:
        row = design.createobjs[action.parameter]
        parent = design.object_id(v["parent"])
        design.createobjs[action.parameter] = replace(
            row, parent=parent, art_spec_mode=v["art_spec_mode"], package=v["package"],
            article=v["article"], var_code=v["var_code"], arg1=v["arg1"], arg2=v["arg2"], arg3=v["arg3"])
    elif action.kind is ActionKind.SHOW_MEDIA:
        row = design.extmedia[action.parameter]
        design.extmedia[action.parameter] = replace(
            row, type=v["type"], media=v["media"], language=v["language"])
    elif action.kind is ActionKind.DIM_CHANGE:
        row = design.dimchanges[action.parameter]
        if "entries" in v:
            entries = v["entries"]
            if not entries:
                raise DesignError("A dimension change needs at least one entry.")
            row.entries = [
                replace(old, **entry) if isinstance(entry, dict) and i < len(row.entries)
                else (DimChangeEntry(**entry) if isinstance(entry, dict) else entry)
                for i, (old, entry) in enumerate(zip(row.entries, entries))
            ] + [DimChangeEntry(**entry) for entry in entries[len(row.entries):] if isinstance(entry, dict)]
        else:
            if not row.entries:
                raise DesignError(f"dimension change {row.id} has no entries")
            first = row.entries[0]
            row.entries[0] = replace(first, dimension=v["dimension"], property=v["property"],
                                     multiplier=str(v["multiplier"]), precision=str(v["precision"]),
                                     condition=v["entry_condition"])
    elif action.kind is ActionKind.MESSAGE:
        row = design.messages[action.parameter]
        arg_type = v.get("arg_type", row.arg_type)
        argument = v["argument"]
        if arg_type not in ("Text", "Method"):
            raise DesignError(f"unsupported message argument type {arg_type!r}")
        if arg_type == "Text" and argument not in design.texts:
            raise DesignError(f"text {argument!r} is not defined")
        if arg_type == "Method" and not any(
            candidate.kind is ActionKind.METHOD_CALL and candidate.id == argument
            for candidate in design.actions.values()
        ):
            raise DesignError(f"method-call action {argument!r} is not defined")
        design.messages[action.parameter] = replace(row, arg_type=arg_type, argument=argument)
    elif action.kind is ActionKind.METHOD_CALL:
        row = design.methodcalls[action.parameter]
        design.methodcalls[action.parameter] = replace(
            row, call_type=v["call_type"], context=v["context"], method=v["method"],
            arguments=v["arguments"], basename=v["basename"])
    elif action.kind is ActionKind.PROP_EDIT:
        row = design.propedits[action.parameter]
        title = v["title"]
        if title and title not in design.texts:
            raise DesignError(f"text {title!r} is not defined")
        # The compact editor may submit only names. Preserve existing per-row conditions and
        # state restrictions for matching names; new names receive the model defaults.
        old_props = {item.property: item for item in row.props}
        old_classes = {item.prop_class: item for item in row.classes}
        props = [
            PropEditProp(name, condition, state) if condition or state != "None"
            else old_props.get(name, PropEditProp(name))
            for name, condition, state in v["props"]
        ]
        classes = [
            PropEditClass(name, condition, state) if condition or state != "None"
            else old_classes.get(name, PropEditClass(name))
            for name, condition, state in v["classes"]
        ]
        if not props and not classes:
            raise DesignError("A property editor needs at least one property or property class.")
        row.title, row.props, row.classes = title, props, classes
    else:
        raise DesignError(f"{action.kind.value} parameters are not editable through this editor yet")
    mark_customized(design, "action", aid)
    parameter_table = parameter_tables.get(action.kind)
    if parameter_table:
        mark_customized(design, parameter_table, action.parameter)


def edit_choice(design: OapDesign, choice_id: str, *, title: str, view_type: str, argument: str) -> None:
    """Edit an ActionChoice header while preserving its ID, action, and action-list items."""
    choice = design.choices.get(choice_id)
    if choice is None:
        raise DesignError(f"choice {choice_id!r} is not defined")
    if view_type not in ("", "List", "Tile"):
        raise DesignError(f"unsupported choice view type {view_type!r}")
    if view_type == "Tile" and argument not in ("small", "medium", "large"):
        raise DesignError("Tile view requires a small, medium or large argument.")
    if view_type != "Tile" and argument:
        raise DesignError("Only Tile view accepts a size argument.")
    if title and title not in design.texts:
        raise DesignError(f"text {title!r} is not defined")
    choice.title = title
    choice.view_type = view_type
    choice.argument = argument
    mark_customized(design, "actionchoice", choice_id)


def edit_choice_item(design: OapDesign, choice_id: str, index: int, *, action: str, text: str,
                     image: str, condition: str) -> None:
    """Edit one ActionList row without changing its owning choice or row position."""
    choice = design.choices.get(choice_id)
    if choice is None:
        raise DesignError(f"choice {choice_id!r} is not defined")
    if index < 0 or index >= len(choice.items):
        raise DesignError(f"choice item {index + 1} does not exist")
    if action not in design.actions:
        raise DesignError(f"action {action!r} is not defined")
    if text and text not in design.texts:
        raise DesignError(f"text {text!r} is not defined")
    if image and image not in design.images:
        raise DesignError(f"image {image!r} is not defined")
    item = choice.items[index]
    item.action, item.text, item.image, item.condition = action, text, image, condition
    mark_customized(design, "actionlist", choice.list_id)


def move_choice_item(design: OapDesign, choice_id: str, index: int, delta: int) -> None:
    choice = design.choices.get(choice_id)
    if choice is None:
        raise DesignError(f"choice {choice_id!r} is not defined")
    if index < 0 or index >= len(choice.items):
        raise DesignError(f"choice item {index + 1} does not exist")
    target = max(0, min(len(choice.items) - 1, index + delta))
    choice.items.insert(target, choice.items.pop(index))
    mark_customized(design, "actionlist", choice.list_id)


def edit_method_call_object(design: OapDesign, object_id: str, action_id: str) -> None:
    """Change the method-call action behind an object without changing the object's identity."""
    row = design.objects.get(object_id)
    if row is None:
        raise DesignError(f"object {object_id!r} is not defined")
    action = design.actions.get(action_id)
    if action is None or action.kind is not ActionKind.METHOD_CALL:
        raise DesignError(f"{action_id!r} is not a defined MethodCall action")
    design.objects[object_id] = replace(row, argument1=action_id)
    mark_customized(design, "object", object_id)


def edit_action_objects(design: OapDesign, action_id: str, objects: list[str] | tuple[str, ...]) -> None:
    """Replace an action's object targets after resolving every object ID."""
    action = design.actions.get(action_id)
    if action is None:
        raise DesignError(f"action {action_id!r} is not defined")
    if action.kind in {ActionKind.ACTION_CHOICE, ActionKind.CREATE_OBJ, ActionKind.DIM_CHANGE,
                       ActionKind.MESSAGE, ActionKind.SHOW_MEDIA, ActionKind.NO_ACTION}:
        raise DesignError(f"{action.kind.value} does not support object targets")
    resolved = tuple(design.object_id(value[3:] if value.startswith("OB_") else value) for value in objects)
    if not resolved:
        raise DesignError("At least one target object is required.")
    if len(set(resolved)) != len(resolved):
        raise DesignError("Target objects must be unique.")
    action.objects = resolved
    mark_customized(design, "action", action_id)
