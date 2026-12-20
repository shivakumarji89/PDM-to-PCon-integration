"""Relationship graph for the generated OAP table snapshot.

The graph is derived from the native table engine output, never from a second
copy of design data. Nodes identify concrete CSV rows; edges identify known
OAP references between those rows. Unknown/free-form fields are deliberately
not guessed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from services.oap_studio.oap_tables.schema import SCHEMAS, TABLE_ORDER


@dataclass(frozen=True, order=True)
class RowRef:
    table: str
    row: int
    key: tuple[str, ...]


@dataclass(frozen=True, order=True)
class Relationship:
    source: RowRef
    target: RowRef
    field: str
    kind: str


@dataclass(frozen=True)
class RelationshipGraph:
    rows: tuple[RowRef, ...]
    relationships: tuple[Relationship, ...]

    def outgoing(self, ref: RowRef) -> tuple[Relationship, ...]:
        return tuple(edge for edge in self.relationships if edge.source == ref)

    def incoming(self, ref: RowRef) -> tuple[Relationship, ...]:
        return tuple(edge for edge in self.relationships if edge.target == ref)

    def references_to(self, ref: RowRef) -> tuple[Relationship, ...]:
        return self.incoming(ref)

    def find(self, table: str, key: Iterable[str]) -> RowRef | None:
        wanted = tuple(str(value) for value in key)
        return next((row for row in self.rows if row.table == table and row.key == wanted), None)


# (source table, source field, target table, target key fields, relationship kind)
# Only references whose meaning is defined by the OAP schema/design model are listed.
_REFERENCE_FIELDS = (
    ("article2type", "TypeID", "type", ("TypeID",), "article-type"),
    ("type", "Interactors", "interactor", ("Interactor",), "type-interactor"),
    ("metatype2type", "TypeID", "type", ("TypeID",), "metatype-type"),
    ("interactor", "Actions", "action", ("Action",), "interactor-action"),
    ("symboldisplay", "Interactor", "interactor", ("Interactor",), "symbol-display-owner"),
    ("symboldisplay", "Offset", "numtripel", ("ID",), "symbol-offset"),
    ("symboldisplay", "Direction", "numtripel", ("ID",), "symbol-direction"),
    ("symboldisplay", "OrientationX", "numtripel", ("ID",), "symbol-orientation"),
    ("action", "Parameter", None, (), "action-parameter"),
    ("action", "Objects", "object", ("ID",), "action-object"),
    ("actionlist", "Actions", "action", ("Action",), "choice-action"),
    ("actionlist", "TextID", "text", ("ID",), "choice-text"),
    ("actionlist", "ImageID", "image", ("ID",), "choice-image"),
    ("actionchoice", "Title", "text", ("ID",), "choice-title"),
    ("actionchoice", "ListID", "actionlist", ("ID",), "choice-list"),
    ("propedit2", "Title", "text", ("ID",), "property-editor-title"),
    ("propedit2", "Properties", "propeditprops", ("ID",), "property-editor-properties"),
    ("propedit2", "Classes", "propeditclasses", ("ID",), "property-editor-classes"),
    ("createobj", "Parent", "object", ("ID",), "create-object-parent"),
    ("createobj", "PosRotArg1", "object", ("ID",), "create-object-position-reference"),
    ("object", "Argument1", "action", ("Action",), "object-action"),
    ("message", "Argument", "text", ("ID",), "message-text"),
)

_ACTION_PARAMETER_TARGET = {
    "CreateObj": "createobj",
    "PropChange": "propchange",
    "PropEdit2": "propedit2",
    "ActionChoice": "actionchoice",
    "DimChange": "dimchange",
    "MethodCall": "methodcall",
    "Message": "message",
    "ShowMedia": "extmedia",
}


def _column_index(table: str, name: str) -> int:
    return SCHEMAS[table].index_of(name)


def _row_key(table: str, values: tuple[str, ...]) -> tuple[str, ...]:
    schema = SCHEMAS[table]
    return tuple(values[index] for index in schema.unique_on)


def build_relationship_graph(outputs) -> RelationshipGraph:
    """Build a navigable row graph from GeneratedTables.outputs."""
    row_refs: list[RowRef] = []
    indexes: dict[str, dict[tuple[str, ...], RowRef]] = {}
    values_by_ref: dict[RowRef, tuple[str, ...]] = {}

    for table in TABLE_ORDER:
        output = outputs[table]
        indexes[table] = {}
        for number, raw in enumerate(output.rows):
            values = tuple(str(value) for value in raw)
            ref = RowRef(table, number, _row_key(table, values))
            row_refs.append(ref)
            indexes[table][ref.key] = ref
            values_by_ref[ref] = values

    edges: list[Relationship] = []
    for source_table, field, target_table, target_fields, kind in _REFERENCE_FIELDS:
        for source in (ref for ref in row_refs if ref.table == source_table):
            values = values_by_ref[source]
            value = values[_column_index(source_table, field)]
            if not value:
                continue
            if source_table == "action" and field == "Parameter":
                action_type = values[_column_index("action", "Type")]
                target_table = _ACTION_PARAMETER_TARGET.get(action_type)
                if target_table is None:
                    continue
                target_fields = ("ID",)
            if source_table == "symboldisplay" and field == "Offset":
                if values[_column_index("symboldisplay", "OffsetType")] != "Tripel":
                    target_table = None
            if source_table == "createobj" and field == "PosRotArg1":
                if values[_column_index("createobj", "PosRotMode")] != "DataDefined":
                    target_table = None
            if source_table == "message":
                arg_type = values[_column_index("message", "ArgType")]
                target_table = "text" if arg_type == "Text" else "action" if arg_type == "Method" else None
                kind = "message-text" if arg_type == "Text" else "message-method"
            if source_table == "object":
                category = values[_column_index("object", "Category")]
                target_table = "action" if category == "MethodCall" else None
            if target_table is None:
                continue
            target_index = indexes.get(target_table, {})
            target = target_index.get((value,))
            if target is not None:
                edges.append(Relationship(source, target, field, kind))
            elif target_index:
                # Some OAP references address a parent ID whose target table has
                # a compound key (for example ActionList ID + Position). Link
                # every row sharing that parent ID rather than dropping the edge.
                matches = [ref for key, ref in target_index.items() if key and key[0] == value]
                if matches:
                    edges.extend(Relationship(source, ref, field, kind) for ref in matches)
            # List-valued reference columns are serialized as comma/semicolon-separated IDs.
            # Resolve each token independently (Type.Interactors, Interactor.Actions,
            # and Action.Objects); scalar references above remain unchanged.
            if (source_table, field) in {
                ("type", "Interactors"), ("interactor", "Actions"), ("action", "Objects")
            }:
                for token in (part.strip() for part in value.replace(";", ",").split(",")):
                    if not token:
                        continue
                    target = target_index.get((token,))
                    if target is not None:
                        edge = Relationship(source, target, field, kind)
                        if edge not in edges:
                            edges.append(edge)

    # Preserve deterministic order for stable UI rendering and tests.
    return RelationshipGraph(tuple(row_refs), tuple(sorted(set(edges))))
