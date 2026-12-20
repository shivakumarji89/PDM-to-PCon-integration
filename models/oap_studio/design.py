"""OAP design model (M2): everything an OAP package contains besides the article/type bindings of M1.

``OapProject`` (M1) owns articles, types and their bindings. ``OapDesign`` owns interactors, actions, the
action parameter sets, objects, texts, images and number triples. Both together are the input of the table
engine (``services.oap_studio.oap_tables``).

Rules:
* Identifiers are allocated here, once, through the M1 ``OapIdAllocator`` (legal characters, per-table
  uniqueness, case-only clashes). Nothing is rewritten silently; a clash raises ``DesignError``.
* References between objects are always the *full* OAP id (``AC_NA_x``, ``TXT_y``), so the table writers
  stay pure functions of the registries.
* No handle to a service, file or connection lives here.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Iterable, Sequence

from models.oap_studio.model import Finding
from services.oap_studio.allocators import OapIdAllocator, suggest_legal


class DesignError(ValueError):
    """A design operation was refused. ``findings`` carries the M1 finding (code, where, suggestion)."""

    def __init__(self, message: str, findings: Sequence[Finding] = ()) -> None:
        super().__init__(message)
        self.findings = tuple(findings)


class SymbolType(str, Enum):
    """Interactor symbol types of OAP 1.6 (spec 4.6)."""
    ADD = "Add"
    ATTENTION = "Attention"
    CHANGE_DIM_HORIZONTAL = "ChangeDimHorizontal"
    CHANGE_DIM_2_LEFT = "ChangeDim2Left"
    CHANGE_DIM_2_RIGHT = "ChangeDim2Right"
    CHANGE_DIM_VERTICAL = "ChangeDimVertical"
    CHANGE_DIM_DOWN = "ChangeDimDown"
    CHANGE_DIM_UP = "ChangeDimUp"
    DELETE = "Delete"
    DUPLICATE = "Duplicate"
    EDIT = "Edit"
    ELECTRIFICATION = "Electrification"
    FINISH_MODE = "FinishMode"
    FLIP = "Flip"
    LIGHTING = "Lighting"
    MATERIAL = "Material"
    ON_OFF = "OnOff"
    POS_HORIZONTAL = "PosHorizontal"
    POS_2_LEFT = "Pos2Left"
    POS_2_RIGHT = "Pos2Right"
    POS_VERTICAL = "PosVertical"
    POS_DOWN = "PosDown"
    POS_UP = "PosUp"
    ROTATE_NY = "RotateNY"
    ROTATE_NY_90 = "RotateNY90"
    ROTATE_PY = "RotatePY"
    ROTATE_PY_90 = "RotatePY90"
    START_DIM_CHANGE = "StartDimChange"
    VIDEO = "Video"
    VISIBILITY_OFF = "VisibilityOff"
    VISIBILITY_ON = "VisibilityOn"


class SymbolSize(str, Enum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


class ActionKind(str, Enum):
    NO_ACTION = "NoAction"
    PROP_CHANGE = "PropChange"
    PROP_EDIT = "PropEdit2"
    CREATE_OBJ = "CreateObj"
    SHOW_MEDIA = "ShowMedia"
    ACTION_CHOICE = "ActionChoice"
    METHOD_CALL = "MethodCall"
    MESSAGE = "Message"
    DIM_CHANGE = "DimChange"
    DELETE_OBJ = "DeleteObj"
    SELECT_OBJ = "SelectObj"


#: Action kinds whose Objects column has no meaning (spec 4.7).
KINDS_WITHOUT_OBJECTS = frozenset({ActionKind.ACTION_CHOICE, ActionKind.CREATE_OBJ, ActionKind.DIM_CHANGE,
                                   ActionKind.MESSAGE, ActionKind.SHOW_MEDIA, ActionKind.NO_ACTION})
#: Action kinds that open a dialog or mode; at most one per action list, DimChange/Message/ShowMedia alone.
INTERACTIVE_KINDS = frozenset({ActionKind.ACTION_CHOICE, ActionKind.DIM_CHANGE, ActionKind.MESSAGE,
                               ActionKind.PROP_EDIT, ActionKind.SHOW_MEDIA})
SINGLE_ACTION_KINDS = frozenset({ActionKind.DIM_CHANGE, ActionKind.MESSAGE, ActionKind.SHOW_MEDIA})
#: Action kinds that have no parameter table.
KINDS_WITHOUT_PARAMETER = frozenset({ActionKind.NO_ACTION, ActionKind.DELETE_OBJ, ActionKind.SELECT_OBJ})

#: id prefix per action kind, ``AC_<prefix>_<name>`` (golden-pinned for all kinds that occur there).
ACTION_PREFIX = {
    ActionKind.NO_ACTION: "NA", ActionKind.PROP_CHANGE: "PC", ActionKind.PROP_EDIT: "PE",
    ActionKind.CREATE_OBJ: "CO", ActionKind.SHOW_MEDIA: "SM", ActionKind.ACTION_CHOICE: "choice",
    ActionKind.METHOD_CALL: "call", ActionKind.MESSAGE: "MSG", ActionKind.DIM_CHANGE: "DC",
    ActionKind.DELETE_OBJ: "DL", ActionKind.SELECT_OBJ: "SO",
}

STATE_RESTRICTIONS = ("None", "Visible", "VisibleEditable")
VIEW_TYPES = ("List", "Tile")
TILE_SIZES = ("small", "medium", "large")
MESSAGE_ARG_TYPES = ("Text", "Method")
MEDIA_TYPES = ("YouTube", "PIM")
DIM_DIMENSIONS = ("X", "Y", "Z")
OFFSET_TYPES = ("Tripel", "Expr")
VAR_TYPES = ("None", "PVC", "Expr")
OBJECT_CATEGORIES = ("Self", "ParentArticle", "TopArticle", "MethodCall")
BUILTIN_OBJECTS = {"OB_self": "Self", "OB_parent": "ParentArticle", "OB_top": "TopArticle"}


# ---------------------------------------------------------------------------------------------------
# value objects


def num(value) -> str:
    """Render a number or an expression the way the reference tool does (``0``, ``0.1``, ``1.0``)."""
    if isinstance(value, bool):
        raise DesignError("a boolean is not a number")
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


@dataclass(frozen=True)
class NumTripel:
    id: str
    x: str
    y: str
    z: str


@dataclass(frozen=True)
class MethodCallRef:
    """Result of registering a method call: the MethodCall row id, the action id and the object id."""
    action_id: str
    parameter_id: str

    def expr(self) -> str:
        """``methodCall("<action id>")`` as used inside conditions, positions and arguments (spec A.4.15)."""
        return f'methodCall("{self.action_id}")'


@dataclass
class Action:
    id: str
    kind: ActionKind
    condition: str = ""
    parameter: str = ""                 # id in the parameter table of the kind, empty for NoAction etc.
    objects: tuple[str, ...] = ()       # object ids


@dataclass
class SymbolDisplay:
    hidden_mode: str = ""
    offset_type: str = "Tripel"
    offset: str = ""
    direction: str = ""
    view_angle: str = ""
    orientation_x: str = ""


@dataclass
class Interactor:
    id: str
    symbol_type: SymbolType
    symbol_size: SymbolSize
    condition: str = ""
    actions: list[str] = field(default_factory=list)
    symbol_displays: list[SymbolDisplay] = field(default_factory=list)


@dataclass(frozen=True)
class PropChange:
    id: str
    type: str          # "Value" in all golden rows
    property: str
    value: str


@dataclass
class PropEditProp:
    property: str
    condition: str = ""
    state_restr: str = "None"


@dataclass
class PropEditClass:
    prop_class: str
    condition: str = ""
    state_restr: str = "None"


@dataclass
class PropEdit:
    id: str
    title: str                       # text id
    props: list[PropEditProp] = field(default_factory=list)
    classes: list[PropEditClass] = field(default_factory=list)

    @property
    def props_id(self) -> str:
        return "PE_PR_" + self.id[len("PE_"):]

    @property
    def classes_id(self) -> str:
        return "PE_CL_" + self.id[len("PE_"):]


@dataclass
class DimChangeEntry:
    dimension: str
    property: str
    multiplier: str
    precision: str
    condition: str = ""
    separate: str = ""
    third_dim: str = ""


@dataclass
class DimChange:
    id: str
    entries: list[DimChangeEntry] = field(default_factory=list)


@dataclass(frozen=True)
class CreateObj:
    id: str
    parent: str                      # object id
    art_spec_mode: str               # Explicit | Self
    package: str = ""
    article: str = ""
    var_code: str = ""
    pos_rot_mode: str = "DataDefined"
    arg1: str = ""
    arg2: str = ""
    arg3: str = ""


@dataclass(frozen=True)
class MethodCall:
    id: str
    call_type: str                   # Instance | Class
    context: str                     # fully qualified OFML class
    method: str
    arguments: str = ""
    basename: str = ""               # grouping name in the output (defaults to the last class segment)


@dataclass(frozen=True)
class Message:
    id: str
    arg_type: str                    # Text | Method
    argument: str                    # text id | action id of a MethodCall action


@dataclass(frozen=True)
class ExtMedia:
    id: str
    type: str
    media: str
    language: str = ""


@dataclass(frozen=True)
class ObjectDef:
    id: str
    category: str
    argument1: str = ""
    argument2: str = ""
    argument3: str = ""


@dataclass
class ChoiceItem:
    action: str                      # action id (may be an ActionChoice action: nesting)
    text: str = ""                   # text id
    image: str = ""                  # image id
    condition: str = ""


@dataclass
class Choice:
    id: str                          # ACH_x ; its list is ACL_x
    title: str = ""                  # text id
    view_type: str = ""             # "" = automatic: Tile/<size> when the items use tile_<size> images, else List
    argument: str = ""
    items: list[ChoiceItem] = field(default_factory=list)

    @property
    def list_id(self) -> str:
        return "ACL_" + self.id[len("ACH_"):]


@dataclass(frozen=True)
class ImageSize:
    """A directory name for an image set. ``custom`` sizes are always written as ``custom`` (golden 18d)."""
    name: str
    width: int = 0
    height: int = 0

    @staticmethod
    def custom(width: int, height: int) -> "ImageSize":
        return ImageSize("custom", width, height)


@dataclass
class ImageSet:
    id: str
    size: ImageSize
    name: str
    languages: tuple[str, ...] = ("",)         # "" = default / no language
    dprs: tuple[int, ...] = (1, 2)


@dataclass(frozen=True)
class TextRow:
    """A row of a previously existing ``oap_text.csv``."""
    id: str
    language: str
    text: str


# ---------------------------------------------------------------------------------------------------
# method call id encoding (golden-pinned for '@' symbols, literals, class calls and nested calls)

_UNSAFE = re.compile(r"[^A-Za-z0-9_]")


def encode_argument(arg: str) -> str:
    """One method-call argument as part of an id: every character outside ``[A-Za-z0-9_]`` becomes
    ``_<hex>`` (golden: ``@`` -> ``_40``). Only ``@`` is pinned by golden data; other characters follow the
    same rule and are marked unverified in the documentation."""
    return _UNSAFE.sub(lambda m: "_%02x" % ord(m.group(0)), arg)


def method_call_key(basename: str, method: str, arguments: Sequence[str], call_type: str) -> str:
    """``<basename>_<method>[__<encoded args>][_s]``; arguments containing a nested ``methodCall(`` are
    replaced by a 16 hex digit hash. The hash function of the reference tool is not reproducible (see
    docs); ours is sha256 over the argument string, so ids are stable and collision checked, but they differ
    from the reference ids in those cases."""
    key = f"{basename}_{method}"
    if arguments:
        if any("methodCall(" in a for a in arguments):
            key += "__" + hashlib.sha256(",".join(arguments).encode("utf-8")).hexdigest()[:16]
        else:
            key += "__" + "_".join(encode_argument(a) for a in arguments)
    if call_type == "Class":
        key += "_s"
    return key


def symbol(name: str) -> str:
    """An OFML symbol argument (``@Name``)."""
    return "@" + name


# ---------------------------------------------------------------------------------------------------
# the design aggregate


@dataclass
class OapDesign:
    interactors: dict[str, Interactor] = field(default_factory=dict)
    actions: dict[str, Action] = field(default_factory=dict)
    numtripels: dict[str, NumTripel] = field(default_factory=dict)
    propchanges: dict[str, PropChange] = field(default_factory=dict)
    propedits: dict[str, PropEdit] = field(default_factory=dict)
    dimchanges: dict[str, DimChange] = field(default_factory=dict)
    createobjs: dict[str, CreateObj] = field(default_factory=dict)
    methodcalls: dict[str, MethodCall] = field(default_factory=dict)
    messages: dict[str, Message] = field(default_factory=dict)
    extmedia: dict[str, ExtMedia] = field(default_factory=dict)
    objects: dict[str, ObjectDef] = field(default_factory=dict)
    choices: dict[str, Choice] = field(default_factory=dict)
    texts: dict[str, dict[str, str]] = field(default_factory=dict)       # text id -> {language: value}
    images: dict[str, ImageSet] = field(default_factory=dict)
    type_interactors: dict[str, list[str]] = field(default_factory=dict)  # type name -> interactor ids
    language_modes: dict[str, str] = field(default_factory=dict)         # language -> update mode override
    extra_languages: list[str] = field(default_factory=list)             # languages beyond the project's
    existing_text_rows: list[TextRow] = field(default_factory=list)
    # table:id -> standard | project-specific | customized; absent entries default to project-specific.
    record_lifecycle: dict[str, str] = field(default_factory=dict)
    ids: OapIdAllocator = field(default_factory=OapIdAllocator, repr=False)

    # -- identity helpers ----------------------------------------------------------------------
    def _allocate(self, table: str, role: str, name: str, prefix_inner: str = "") -> str:
        result = self.ids.allocate(table, role, prefix_inner + name, owner=prefix_inner + name)
        if not result.ok:
            findings = result.findings
            if prefix_inner and findings[0].suggestion:       # suggest a fix for the user's name, not the id part
                findings = (replace(findings[0], suggestion=suggest_legal(name)),) + tuple(findings[1:])
            raise DesignError(findings[0].message, findings)
        return result.oap_id

    def _fresh(self, registry: dict, key: str, what: str) -> None:
        if key in registry:
            raise DesignError(f"{what} {key!r} already exists")

    # -- number triples, texts, images ----------------------------------------------------------
    def add_numtripel(self, name: str, x, y, z) -> str:
        nid = self._allocate("numtripel", "numtripel", name)
        triple = NumTripel(nid, num(x), num(y), num(z))
        known = self.numtripels.get(nid)
        if known is not None and known != triple:
            raise DesignError(f"number triple {nid!r} already exists with different values")
        self.numtripels[nid] = triple
        return nid

    def add_text(self, name: str, translations: dict[str, str] | None = None) -> str:
        # Accept a suffix or a complete styleguide ID from imported/manual input.
        name = name[4:] if name.startswith("TXT_") else name
        tid = "TXT_" + name
        if tid not in self.texts:
            self._allocate("text", "text", name)
            self.texts[tid] = {}
        for lang, value in (translations or {}).items():
            self.texts[tid][lang] = value
        return tid

    def add_image_set(self, name: str, size: ImageSize, languages: Iterable[str] = ("",),
                      dprs: Iterable[int] = (1, 2)) -> str:
        name = name[4:] if name.startswith("IMG_") else name
        iid = "IMG_" + name
        if iid not in self.images:
            self._allocate("image", "image", name)
            self.images[iid] = ImageSet(iid, size, name, tuple(languages), tuple(dprs))
        return iid

    # -- objects and method calls ---------------------------------------------------------------
    def object_id(self, name: str) -> str:
        """Id of a built-in (``self``/``parent``/``top``) or user-defined object."""
        oid = "OB_" + name
        if oid not in BUILTIN_OBJECTS and oid not in self.objects:
            raise DesignError(f"object {oid!r} is not defined")
        return oid

    def method_call(self, context: str, method: str, arguments: Sequence = (), *, obj: str = "self",
                    basename: str | None = None, call_type: str = "Instance") -> MethodCallRef:
        if call_type not in ("Instance", "Class"):
            raise DesignError(f"method call type {call_type!r} must be Instance or Class")
        base = basename or context.rsplit("::", 1)[-1]
        args = tuple(num(a) for a in arguments)
        key = method_call_key(base, method, args, call_type)
        mc_id, ac_id = "MC_" + key, "AC_call_" + key
        row = MethodCall(mc_id, call_type, context, method, ",".join(args), base)
        known = self.methodcalls.get(mc_id)
        if known is not None and known != row:
            raise DesignError(f"method call id {mc_id!r} would stand for two different calls")
        self.methodcalls[mc_id] = row
        action = Action(ac_id, ActionKind.METHOD_CALL, "", mc_id, (self.object_id(obj),))
        known_action = self.actions.get(ac_id)
        if known_action is not None and known_action.objects != action.objects:
            raise DesignError(f"action {ac_id!r} is already bound to another object")
        self.actions[ac_id] = action
        return MethodCallRef(ac_id, mc_id)

    def add_method_call_object(self, name: str, call: MethodCallRef) -> str:
        name = name[3:] if name.startswith("OB_") else name
        oid = self._allocate("object", "objectbase", name)
        self._fresh(self.objects, oid, "object")
        self.objects[oid] = ObjectDef(oid, "MethodCall", call.action_id)
        return oid

    # -- actions ------------------------------------------------------------------------------
    def _add_action(self, kind: ActionKind, name: str, parameter: str = "", condition: str = "",
                    objects: Sequence[str] = ()) -> Action:
        aid = self._allocate("action", "action", name, ACTION_PREFIX[kind] + "_")
        self._fresh(self.actions, aid, "action")
        action = Action(aid, kind, condition, parameter, tuple(objects))
        self.actions[aid] = action
        return action

    def _objects(self, objects: Sequence[str]) -> tuple[str, ...]:
        return tuple(self.object_id(o) for o in objects)

    def add_no_action(self, name: str, condition: str = "") -> Action:
        return self._add_action(ActionKind.NO_ACTION, name, condition=condition)

    def add_prop_change(self, name: str, prop: str, value: str, *, objects: Sequence[str] = ("self",),
                        condition: str = "", change_type: str = "Value") -> Action:
        pid = self._allocate("propchange", "propchange", name)
        self._fresh(self.propchanges, pid, "property change")
        self.propchanges[pid] = PropChange(pid, change_type, prop, value)
        return self._add_action(ActionKind.PROP_CHANGE, name, pid, condition, self._objects(objects))

    def add_prop_edit(self, name: str, title: str, props: Sequence[str | PropEditProp] = (),
                      classes: Sequence[str | PropEditClass] = (), *, state_restr: str = "None",
                      objects: Sequence[str] = ("self",), condition: str = "") -> Action:
        eid = self._allocate("propedit", "propedit", name)
        self._fresh(self.propedits, eid, "property editor")
        self.propedits[eid] = PropEdit(
            eid, self.add_text(title),
            [p if isinstance(p, PropEditProp) else PropEditProp(p, "", state_restr) for p in props],
            [c if isinstance(c, PropEditClass) else PropEditClass(c, "", state_restr) for c in classes])
        return self._add_action(ActionKind.PROP_EDIT, name, eid, condition, self._objects(objects))

    def add_create_obj(self, name: str, parent: str = "parent", *, art_spec_mode: str = "Explicit",
                       package: str = "", article: str = "", var_code: str = "",
                       pos_rot_mode: str = "DataDefined", arg1: str = "", arg2: str = "", arg3: str = "",
                       condition: str = "") -> Action:
        cid = self._allocate("createobj", "createobj", name)
        self._fresh(self.createobjs, cid, "create object")
        self.createobjs[cid] = CreateObj(cid, self.object_id(parent), art_spec_mode, package, article, var_code,
                                         pos_rot_mode, arg1, arg2, arg3)
        return self._add_action(ActionKind.CREATE_OBJ, name, cid, condition)

    def add_show_media(self, name: str, media_type: str, media: str, language: str = "",
                       condition: str = "") -> Action:
        xid = self._allocate("extmedia", "extmedia", name)
        self._fresh(self.extmedia, xid, "external media")
        self.extmedia[xid] = ExtMedia(xid, media_type, media, language)
        return self._add_action(ActionKind.SHOW_MEDIA, name, xid, condition)

    def add_dim_change(self, name: str, dimension: str, prop: str, multiplier, precision,
                       condition: str = "") -> Action:
        did = self._allocate("dimchange", "dimchange", name)
        self._fresh(self.dimchanges, did, "dimension change")
        self.dimchanges[did] = DimChange(did, [DimChangeEntry(dimension, prop, num(multiplier), num(precision))])
        return self._add_action(ActionKind.DIM_CHANGE, name, did, condition)

    def add_dim_change_entry(self, action: Action, dimension: str, prop: str, multiplier, precision,
                             condition: str = "") -> None:
        self.dimchanges[action.parameter].entries.append(
            DimChangeEntry(dimension, prop, num(multiplier), num(precision), condition))

    def add_message(self, name: str, arg_type: str, argument: str) -> str:
        mid = self._allocate("message", "message", name)
        self._fresh(self.messages, mid, "message")
        self.messages[mid] = Message(mid, arg_type, argument)
        return mid

    def add_message_action(self, name: str, message_id: str, condition: str = "") -> Action:
        return self._add_action(ActionKind.MESSAGE, name, message_id, condition)

    def add_delete_obj(self, name: str, objects: Sequence[str], condition: str = "") -> Action:
        return self._add_action(ActionKind.DELETE_OBJ, name, "", condition, self._objects(objects))

    def add_select_obj(self, name: str, obj: str, condition: str = "") -> Action:
        return self._add_action(ActionKind.SELECT_OBJ, name, "", condition, self._objects([obj]))

    def add_choice(self, name: str, title: str | None = None, *, view_type: str = "",
                   argument: str = "", condition: str = "") -> Choice:
        cid = self._allocate("actionchoice", "actionchoice", name)
        self._fresh(self.choices, cid, "action choice")
        self._allocate("actionlist", "actionlist", name)
        choice = Choice(cid, self.add_text(title) if title else "", view_type, argument)
        self.choices[cid] = choice
        self._add_action(ActionKind.ACTION_CHOICE, name, cid, condition)
        return choice

    def choice_action_id(self, choice: Choice) -> str:
        return "AC_choice_" + choice.id[len("ACH_"):]

    def add_choice_item(self, choice: Choice, action: Action | str, text: str | None = None,
                        image: str = "", condition: str = "") -> None:
        action_id = action.id if isinstance(action, Action) else action
        choice.items.append(ChoiceItem(action_id, self.add_text(text) if text else "", image, condition))

    def add_nested_choice(self, parent: Choice, name: str, title: str | None = None,
                          text: str | None = None) -> Choice:
        child = self.add_choice(name, title)
        self.add_choice_item(parent, self.choice_action_id(child), text)
        return child

    # -- interactors --------------------------------------------------------------------------
    def add_interactor(self, name: str, symbol_type: SymbolType, symbol_size: SymbolSize,
                       actions: Sequence[Action | str] = (), condition: str = "",
                       default_position: bool = True) -> Interactor:
        iid = self._allocate("interactor", "interactor", name)
        self._fresh(self.interactors, iid, "interactor")
        ia = Interactor(iid, SymbolType(symbol_type), SymbolSize(symbol_size), condition,
                        [a.id if isinstance(a, Action) else a for a in actions])
        if default_position:
            nt = self.add_numtripel(name, 0, 0, 0)
            ia.symbol_displays.append(SymbolDisplay(offset_type="Tripel", offset=nt))
        self.interactors[iid] = ia
        return ia

    def add_choicelist_interactor(self, name: str, title: str | None = None) -> tuple[Interactor, Choice]:
        choice = self.add_choice(name, title)
        ia = self.add_interactor(name, SymbolType.ADD, SymbolSize.LARGE, [self.choice_action_id(choice)])
        return ia, choice

    def add_propedit_interactor(self, name: str, title: str, props: Sequence = (), classes: Sequence = (), *,
                                state_restr: str = "None", symbol_type: SymbolType = SymbolType.EDIT,
                                symbol_size: SymbolSize = SymbolSize.SMALL) -> Interactor:
        action = self.add_prop_edit(name, title, props, classes, state_restr=state_restr)
        return self.add_interactor(name, symbol_type, symbol_size, [action])

    def add_message_interactor(self, name: str, text: str) -> Interactor:
        """Static message interactor: message ``MSG_<name>`` on text ``TXT_<text>``, symbol Attention/medium."""
        msg = self.add_message(name, "Text", self.add_text(text))
        action = self.add_message_action(name, msg)
        return self.add_interactor(name, SymbolType.ATTENTION, SymbolSize.MEDIUM, [action])

    def add_dynamic_message_interactor(self, name: str, call: MethodCallRef) -> Interactor:
        msg = self.add_message(name, "Method", call.action_id)
        action = self.add_message_action(name, msg)
        return self.add_interactor(name, SymbolType.ATTENTION, SymbolSize.MEDIUM, [action])

    def set_position(self, ia: Interactor, x, y, z, index: int = 0) -> str:
        """Set the offset triple of the interactor's symbol display ``index`` (name ``NT_<interactor>``)."""
        sd = ia.symbol_displays[index]
        name = sd.offset[len("NT_"):] if sd.offset.startswith("NT_") else ia.id[len("IA_"):]
        self.numtripels.pop("NT_" + name, None)
        sd.offset_type, sd.offset = "Tripel", self.add_numtripel(name, x, y, z)
        return sd.offset

    def set_position_expr(self, ia: Interactor, expression: str, index: int = 0) -> None:
        sd = ia.symbol_displays[index]
        sd.offset_type, sd.offset = "Expr", expression

    def add_symbol_display(self, ia: Interactor, offset: NumTripel | str, **kw) -> SymbolDisplay:
        sd = SymbolDisplay(offset_type="Tripel", offset=offset.id if isinstance(offset, NumTripel) else offset, **kw)
        ia.symbol_displays.append(sd)
        return sd

    def share_symbol_displays(self, ia: Interactor, source: Interactor) -> None:
        """``ia`` uses the symbol displays of ``source`` (golden 10); its own default triple is dropped."""
        own = [sd.offset for sd in ia.symbol_displays if sd.offset_type == "Tripel"]
        ia.symbol_displays = [SymbolDisplay(**vars(sd)) for sd in source.symbol_displays]
        for nid in own:
            if not any(sd.offset == nid for i in self.interactors.values() for sd in i.symbol_displays):
                self.numtripels.pop(nid, None)

    #: direction triples pinned by golden data (12_make3d, G03)
    DIRECTIONS = {"FrontView": (0, 0, 1), "RearView": (0, 0, -1), "TopView": (0, 1, 0)}
    ORIENTATIONS = {"X": (1, 0, 0)}

    def make_3d(self, sd: SymbolDisplay, direction: str, view_angle: str, orientation: str = "X") -> None:
        if direction not in self.DIRECTIONS:
            raise DesignError(f"direction {direction!r} has no pinned vector; known: {sorted(self.DIRECTIONS)}")
        if orientation not in self.ORIENTATIONS:
            raise DesignError(f"orientation {orientation!r} has no pinned vector; known: {sorted(self.ORIENTATIONS)}")
        sd.direction = self.add_numtripel(f"SymbolDirection_{direction}", *self.DIRECTIONS[direction])
        sd.view_angle = str(view_angle)
        sd.orientation_x = self.add_numtripel(f"SymbolOrientationX_{orientation}", *self.ORIENTATIONS[orientation])

    # -- types and languages -------------------------------------------------------------------
    def assign_interactor(self, type_name: str, interactor: Interactor | str) -> None:
        """Assign an existing interactor to a type once; preserve its explicit display order."""
        iid = interactor.id if isinstance(interactor, Interactor) else interactor
        if iid not in self.interactors:
            raise DesignError(f"interactor {iid!r} is not defined")
        assigned = self.type_interactors.setdefault(type_name, [])
        if iid in assigned:
            raise DesignError(f"{iid} is already assigned to type {type_name!r}")
        assigned.append(iid)

    def set_language_mode(self, language: str, mode: str) -> None:
        self.language_modes[language] = mode
        if language not in self.extra_languages:
            self.extra_languages.append(language)

    def set_translation(self, text_id: str, language: str, value: str) -> None:
        if text_id not in self.texts:
            raise DesignError(f"text {text_id!r} is not defined")
        self.texts[text_id][language] = value
