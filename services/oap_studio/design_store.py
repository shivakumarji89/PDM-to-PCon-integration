"""JSON (de)serialisation of an ``OapDesign``. Strict: unknown fields are refused, ids are re-registered in the
allocator so that later additions keep colliding correctly."""
from __future__ import annotations

import dataclasses
import typing
from enum import Enum

from models.oap_studio import design as d
from models.oap_studio.design import ACTION_PREFIX, ActionKind, OapDesign
from services.oap_studio.allocators import PREFIXES


class DesignFormatError(ValueError):
    pass


def _dump(value):
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _dump(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {k: _dump(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_dump(v) for v in value]
    return value


def _load(tp, data):
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin in (list, tuple):
        items = [_load(args[0], x) for x in data]
        return tuple(items) if origin is tuple else items
    if origin is dict:
        return {k: _load(args[1], v) for k, v in data.items()}
    if isinstance(tp, type) and issubclass(tp, Enum):
        return tp(data)
    if dataclasses.is_dataclass(tp):
        hints = typing.get_type_hints(tp)
        names = {f.name for f in dataclasses.fields(tp)}
        extra = set(data) - names
        if extra:
            raise DesignFormatError(f"unknown field(s) {sorted(extra)} in {tp.__name__}")
        return tp(**{n: _load(hints[n], data[n]) for n in names if n in data})
    return data


_REGISTRIES: dict[str, type] = {
    "interactors": d.Interactor, "actions": d.Action, "numtripels": d.NumTripel, "propchanges": d.PropChange,
    "propedits": d.PropEdit, "dimchanges": d.DimChange, "createobjs": d.CreateObj, "methodcalls": d.MethodCall,
    "messages": d.Message, "extmedia": d.ExtMedia, "objects": d.ObjectDef, "choices": d.Choice,
    "images": d.ImageSet,
}
_PLAIN = ("texts", "type_interactors", "language_modes", "extra_languages", "record_lifecycle")


def design_to_dict(design: OapDesign) -> dict:
    out: dict = {name: {k: _dump(v) for k, v in getattr(design, name).items()} for name in _REGISTRIES}
    for name in _PLAIN:
        out[name] = _dump(getattr(design, name))
    out["existing_text_rows"] = [_dump(r) for r in design.existing_text_rows]
    return out


def design_from_dict(data: dict) -> OapDesign:
    if not isinstance(data, dict):
        raise DesignFormatError("design must be a JSON object")
    extra = set(data) - set(_REGISTRIES) - set(_PLAIN) - {"existing_text_rows"}
    if extra:
        raise DesignFormatError(f"unknown design field(s): {sorted(extra)}")
    design = OapDesign()
    try:
        for name, cls in _REGISTRIES.items():
            setattr(design, name, {k: _load(cls, v) for k, v in data.get(name, {}).items()})
        design.texts = {k: dict(v) for k, v in data.get("texts", {}).items()}
        design.type_interactors = {k: list(v) for k, v in data.get("type_interactors", {}).items()}
        design.language_modes = dict(data.get("language_modes", {}))
        design.extra_languages = list(data.get("extra_languages", []))
        design.record_lifecycle = dict(data.get("record_lifecycle", {}))
        invalid_lifecycle = {key: value for key, value in design.record_lifecycle.items()
                             if value not in {"standard", "project-specific", "customized"}}
        if invalid_lifecycle:
            raise DesignFormatError(f"invalid record lifecycle values: {invalid_lifecycle}")
        design.existing_text_rows = [_load(d.TextRow, r) for r in data.get("existing_text_rows", [])]
    except DesignFormatError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise DesignFormatError(f"invalid design: {exc}") from exc
    register_ids(design)
    return design


def register_ids(design: OapDesign) -> None:
    """Re-register every allocated id in the design's allocator (ids and their owners are derived, not stored)."""
    ids = design.ids

    def reg(table: str, role: str, oap_id: str, owner_prefix: str = "") -> None:
        prefix = PREFIXES[role] if role in PREFIXES else ""
        name = oap_id[len(prefix):] if oap_id.startswith(prefix) else oap_id
        ids.restore(table, oap_id, owner_prefix + name)

    for k in design.numtripels:
        reg("numtripel", "numtripel", k)
    for k in design.texts:
        reg("text", "text", k)
    for k in design.images:
        reg("image", "image", k)
    for k in design.objects:
        reg("object", "objectbase", k)
    for k in design.propchanges:
        reg("propchange", "propchange", k)
    for k in design.propedits:
        reg("propedit", "propedit", k)
    for k in design.createobjs:
        reg("createobj", "createobj", k)
    for k in design.dimchanges:
        reg("dimchange", "dimchange", k)
    for k in design.extmedia:
        reg("extmedia", "extmedia", k)
    for k in design.messages:
        reg("message", "message", k)
    for k in design.interactors:
        reg("interactor", "interactor", k)
    for k, c in design.choices.items():
        reg("actionchoice", "actionchoice", k)
        reg("actionlist", "actionlist", c.list_id)
    for k, a in design.actions.items():
        if a.kind is ActionKind.METHOD_CALL:
            continue                                   # written directly by ``method_call``, never allocated
        ids.restore("action", k, k[len("AC_"):])
