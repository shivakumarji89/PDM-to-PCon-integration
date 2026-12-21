"""Explicit schema of all 22 OAP 1.6 tables.

Sources (clean-room): the OAP 1.6.1 specification (chapter 4 field tables, Figure 1) for names, order and
key/mandatory/optional status; ``docs/oap_studio/golden_reference_inventory.md`` for the cases where the
reference tool writes an empty value for a field the specification calls mandatory (``tolerated_empty``);
the EBase field names/types are the standard OAP 1.6 ``oap.inp_descr`` vocabulary (written by us, from this
schema).

Roles
* ``key``        part of the table key (spec "Key" column)
* ``mandatory``  spec "Oblig." = X; an empty value is an ERROR unless ``tolerated_empty``
* ``optional``   may be empty
``tolerated_empty``: the spec marks the field mandatory but the reference tool writes it empty for action
types or rows that need no value (inventory section 2); an empty value is accepted there.
``key_optional``: key field that may be empty ("any language", empty variant).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Column:
    name: str                        # specification name (error messages)
    ebase: str                       # EBase field name
    role: str                        # key | mandatory | optional
    etype: str = "vstring"           # EBase type
    tolerated_empty: bool = False
    key_optional: bool = False

    @property
    def must_have_value(self) -> bool:
        return self.role in ("key", "mandatory") and not (self.tolerated_empty or self.key_optional)


@dataclass(frozen=True)
class TableSchema:
    name: str                        # specification name
    stem: str                        # file stem: oap_<stem>.csv
    columns: tuple[Column, ...]
    unique_on: tuple[int, ...] = (0,)       # column indexes whose combination must be unique per file
    hidx_link: bool = False                 # EBase "link" flag on the first column
    indexes: tuple[tuple[str, ...], ...] = ()
    optional_by_spec: bool = True           # spec "Obligatory table: no" (the file is still always written)

    @property
    def filename(self) -> str:
        return f"oap_{self.stem}.csv"

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def index_of(self, column: str) -> int:
        return self.names.index(column)


def _c(name, ebase, role, etype="vstring", **kw) -> Column:
    return Column(name, ebase, role, etype, **kw)


K, M, O = "key", "mandatory", "optional"

SCHEMAS: dict[str, TableSchema] = {s.stem: s for s in (
    TableSchema("Version", "version", (_c("FormatVersion", "format_version", M),), (0,), optional_by_spec=False),
    TableSchema("Type", "type", (
        _c("TypeID", "type_id", K), _c("GeneralInfo", "general_info", O),
        _c("PropChangeActions", "prop_change_actions", O), _c("ActiveAttAreas", "active_att_areas", O),
        _c("PassiveAttAreas", "passive_att_areas", O), _c("Interactors", "interactors", O))),
    TableSchema("Article2Type", "article2type", (
        _c("ManufacturerID", "manufacturer_id", K, "string 16"), _c("SeriesID", "series_id", K, "string 16"),
        _c("ArticleID", "article_id", K), _c("VarType", "var_type", K), _c("Variant", "variant", K, key_optional=True),
        _c("TypeID", "type_id", M)), (0, 1, 2, 3, 4),
        indexes=(("manufacturer_id", "series_id", "article_id"),
                 ("manufacturer_id", "series_id", "article_id", "var_type", "variant"))),
    TableSchema("Metatype2Type", "metatype2type", (
        _c("Manufacturer", "manufacturer", K), _c("Series", "series", K), _c("MetatypeID", "metatype_id", K),
        _c("VarType", "var_type", K), _c("Variant", "variant", K, key_optional=True), _c("TypeID", "type_id", M)),
        (0, 1, 2, 3, 4),
        indexes=(("manufacturer", "series", "metatype_id"),
                 ("manufacturer", "series", "metatype_id", "var_type", "variant"))),
    TableSchema("NumTripel", "numtripel", (
        _c("ID", "id", K), _c("X", "x", M), _c("Y", "y", M), _c("Z", "z", M))),
    TableSchema("Interactor", "interactor", (
        _c("Interactor", "interactor", K), _c("Condition", "condition", O), _c("NeedsPlanMode", "needs_plan_mode", O),
        _c("Actions", "actions", M, tolerated_empty=True),      # empty only in N03 (spec: >= 1 action)
        _c("SymbolType", "symbol_type", M), _c("SymbolSize", "symbol_size", M))),
    TableSchema("SymbolDisplay", "symboldisplay", (
        _c("Interactor", "interactor", K), _c("HiddenMode", "hidden_mode", K, key_optional=True),
        _c("OffsetType", "offset_type", K), _c("Offset", "symbol_offset", K), _c("Direction", "direction", O),
        _c("ViewAngle", "view_angle", O), _c("OrientationX", "orientation_x", O)), (0, 1, 2, 3), hidx_link=True),
    TableSchema("Action", "action", (
        _c("Action", "action", K), _c("Condition", "condition", O), _c("Type", "type", M),
        _c("Parameter", "parameter", M, tolerated_empty=True), _c("Objects", "objects", M, tolerated_empty=True))),
    TableSchema("ActionChoice", "actionchoice", (
        _c("ID", "id", K), _c("Title", "title", O), _c("ViewType", "view_type", M),
        _c("Argument", "argument", M, tolerated_empty=True), _c("ListID", "list_id", M))),
    TableSchema("ActionList", "actionlist", (
        _c("ID", "id", K), _c("Position", "position", K, "uint16"), _c("Condition", "condition", O),
        _c("Actions", "actions", M), _c("TextID", "text_id", O), _c("ImageID", "image_id", O)), (0, 1),
        hidx_link=True),
    TableSchema("PropChange", "propchange", (
        _c("ID", "id", K), _c("Type", "type", M), _c("Property", "property", M), _c("Value", "value", M))),
    TableSchema("PropEdit2", "propedit2", (
        _c("ID", "id", K), _c("Title", "title", O), _c("Properties", "properties", O), _c("Classes", "classes", O))),
    TableSchema("PropEditProps", "propeditprops", (
        _c("ID", "id", K), _c("Property", "property", M), _c("Condition", "condition", O),
        _c("StateRestr", "state_restr", M)), (0, 1), hidx_link=True),
    TableSchema("PropEditClasses", "propeditclasses", (
        _c("ID", "id", K), _c("PropClass", "prop_class", M), _c("Condition", "condition", O),
        _c("StateRestr", "state_restr", M)), (0, 1), hidx_link=True),
    TableSchema("DimChange", "dimchange", (
        _c("ID", "id", K), _c("Dimension", "dimension", K), _c("Condition", "condition", O),
        _c("Separate", "separate", M, tolerated_empty=True), _c("ThirdDim", "third_dim", M, tolerated_empty=True),
        _c("Property", "property", M), _c("Multiplier", "multiplier", M), _c("Precision", "precision", M)),
        (0, 1), hidx_link=True),
    TableSchema("CreateObj", "createobj", (
        _c("ID", "id", K), _c("Parent", "parent", O), _c("ArtSpecMode", "art_spec_mode", M),
        _c("Package", "package", O), _c("Article", "article_id", O),
        _c("VarCode", "var_code", M, tolerated_empty=True), _c("PosRotMode", "pos_rot_mode", M),
        _c("PosRotArg1", "pos_rot_arg1", O), _c("PosRotArg2", "pos_rot_arg2", O), _c("PosRotArg3", "pos_rot_arg3", O))),
    TableSchema("MethodCall", "methodcall", (
        _c("ID", "id", K), _c("Type", "type", M, "string 8"), _c("Context", "context", M),
        _c("Method", "method", M), _c("Arguments", "arguments", O))),
    TableSchema("Message", "message", (
        _c("ID", "id", K), _c("ArgType", "arg_type", M), _c("Argument", "argument", M))),
    TableSchema("ExtMedia", "extmedia", (
        _c("ID", "id", K), _c("Language", "language", K, "string 5", key_optional=True), _c("Type", "type", M),
        _c("Media", "media", M)), (0, 1), indexes=(("id", "language"),)),
    TableSchema("Object", "object", (
        _c("ID", "id", K), _c("Category", "category", M), _c("Argument1", "argument1", O),
        _c("Argument2", "argument2", O), _c("Argument3", "argument3", O))),
    TableSchema("Text", "text", (
        _c("ID", "id", K), _c("Language", "language", K, "string 5", key_optional=True), _c("Text", "text", M)),
        (0, 1), indexes=(("id", "language"),)),
    TableSchema("Image", "image", (
        _c("ID", "id", K), _c("Language", "language", K, "string 5", key_optional=True), _c("DPR", "dpr", K, "uint8"),
        _c("File", "file", M)), (0, 1, 2), indexes=(("id", "language"),)),
)}

#: tables in the order of the specification (Figure 1) and of ``oap.inp_descr`` (alphabetical by file)
TABLE_ORDER = tuple(SCHEMAS)
assert len(SCHEMAS) == 22

def schema(stem: str) -> TableSchema:
    return SCHEMAS[stem]
