"""Editing operations on an ``OapDesign`` that the UI needs beyond the ``add_*`` builders: reference queries,
guarded removal, re-ordering and in-place changes. Every removal refuses (``DesignError``) while something
still points at the element, so a design never gets dangling references through the editor."""
from __future__ import annotations

from models.oap_studio.design import (Action, ActionKind, DesignError, Interactor, OapDesign, SymbolDisplay)

#: action kind -> (registry name, allocator table) of its parameter row
_PARAM = {
    ActionKind.PROP_CHANGE: ("propchanges", "propchange"), ActionKind.PROP_EDIT: ("propedits", "propedit"),
    ActionKind.CREATE_OBJ: ("createobjs", "createobj"), ActionKind.SHOW_MEDIA: ("extmedia", "extmedia"),
    ActionKind.DIM_CHANGE: ("dimchanges", "dimchange"), ActionKind.MESSAGE: ("messages", "message"),
    ActionKind.ACTION_CHOICE: ("choices", "actionchoice"), ActionKind.METHOD_CALL: ("methodcalls", ""),
}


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
        add(c.title, c.id)
        for item in c.items:
            add(item.action, c.id)
            add(item.text, c.id)
            add(item.image, c.id)
    for pe in design.propedits.values():
        add(pe.title, pe.id)
    for m in design.messages.values():
        add(m.argument, m.id)
    for o in design.objects.values():
        add(o.argument1, o.id)
    for co in design.createobjs.values():
        add(co.parent, co.id)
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


def move_interactor(design: OapDesign, type_name: str, iid: str, delta: int) -> None:
    ids = design.type_interactors.get(type_name, [])
    i = ids.index(iid)
    j = max(0, min(len(ids) - 1, i + delta))
    ids.insert(j, ids.pop(i))


def add_action_to_interactor(design: OapDesign, ia: Interactor, action: Action | str) -> None:
    aid = action.id if isinstance(action, Action) else action
    if aid not in design.actions:
        raise DesignError(f"action {aid!r} is not defined")
    if aid in ia.actions:
        raise DesignError(f"{aid} is already an action of {ia.id}")
    ia.actions.append(aid)


def remove_action_from_interactor(ia: Interactor, aid: str) -> None:
    if aid not in ia.actions:
        raise DesignError(f"{aid} is not an action of {ia.id}")
    ia.actions.remove(aid)


def remove_choice_item(design: OapDesign, choice_id: str, index: int) -> None:
    choice = design.choices[choice_id]
    del choice.items[index]


def set_interactor_condition(ia: Interactor, condition: str) -> None:
    ia.condition = condition


def set_action_condition(design: OapDesign, aid: str, condition: str) -> None:
    design.actions[aid].condition = condition


def remove_type_references(design: OapDesign, type_name: str) -> None:
    """Called when a type is deleted from the project."""
    design.type_interactors.pop(type_name, None)


def rename_type_references(design: OapDesign, old: str, new: str) -> None:
    if old in design.type_interactors:
        design.type_interactors[new] = design.type_interactors.pop(old)


def unused_elements(design: OapDesign) -> dict[str, list[str]]:
    """Registered elements nothing refers to (informational; the reference tool writes them anyway)."""
    refs = reference_map(design)
    return {
        "interactors": sorted(i for i in design.interactors if i not in refs),
        "texts": sorted(t for t in design.texts if t not in refs),
        "images": sorted(i for i in design.images if i not in refs),
        "numtripels": sorted(n for n in design.numtripels if n not in refs),
    }
