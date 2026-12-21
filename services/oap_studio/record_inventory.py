"""Canonical inventory of OAP source records and their relationships.

The inventory is a read-only projection of the existing StudioProject aggregate. It deliberately
does not own or duplicate records: CSV generation remains the only serializer of these models.
"""
from __future__ import annotations

from dataclasses import dataclass

from models.oap_studio.studio import StudioProject
from services.oap_studio.design_edit import record_lifecycle, reference_map


@dataclass(frozen=True)
class RecordReference:
    source_id: str
    relation: str


@dataclass(frozen=True)
class SourceRecord:
    table: str
    record_id: str
    category: str
    owners: tuple[str, ...] = ()
    references: tuple[RecordReference, ...] = ()


def source_record_inventory(studio: StudioProject) -> tuple[SourceRecord, ...]:
    """Return every registered design record, its owning type(s), and incoming references.

    IDs and table names are the same identifiers used by the native OAP table engine. References
    are derived from the live model, so the inventory cannot become a second source of truth.
    """
    design = studio.design
    incoming = reference_map(design)
    owners_by_interactor: dict[str, list[str]] = {}
    for type_name, interactor_ids in design.type_interactors.items():
        for interactor_id in interactor_ids:
            owners_by_interactor.setdefault(interactor_id, []).append(type_name)

    records: list[SourceRecord] = []

    def reference_kind(reference: str) -> str:
        if ":" in reference:
            return reference.partition(":")[0]
        for prefix, kind in (("IA_", "interactor"), ("AC_", "action"), ("ACH_", "choice"),
                             ("OB_", "object"), ("TXT_", "text"), ("IMG_", "image")):
            if reference.startswith(prefix):
                return kind
        return "record"

    def add(table: str, record_id: str, category: str, owners=()) -> None:
        refs = tuple(
            RecordReference(reference, reference_kind(reference))
            for reference in sorted(incoming.get(record_id, ()))
        )
        lifecycle = record_lifecycle(design, table, record_id)
        records.append(SourceRecord(table, record_id, f"{category} · {lifecycle}", tuple(sorted(set(owners))), refs))

    for oap_type in sorted(studio.project.types, key=lambda item: item.name):
        add("type", oap_type.name, f"OAP type · {len(oap_type.bindings)} article binding(s)")
    for interactor_id, interactor in sorted(design.interactors.items()):
        add("interactor", interactor_id, "Interactor", owners_by_interactor.get(interactor_id, ()))
    for action_id, action in sorted(design.actions.items()):
        add("action", action_id, action.kind.value)
    for record_id in sorted(design.choices):
        add("actionchoice", record_id, "Choice")
        choice = design.choices[record_id]
        if choice.items:
            add("actionlist", choice.list_id, "Choice action list")
    for record_id in sorted(design.numtripels):
        add("numtripel", record_id, "Number triple")
    for record_id in sorted(design.propchanges):
        add("propchange", record_id, "Property change")
    for record_id in sorted(design.propedits):
        add("propedit2", record_id, "Property editor")
        item = design.propedits[record_id]
        add("propeditprops", item.props_id, "Property editor properties")
        add("propeditclasses", item.classes_id, "Property editor classes")
    for record_id in sorted(design.dimchanges):
        add("dimchange", record_id, "Dimension change")
    for record_id in sorted(design.createobjs):
        add("createobj", record_id, "Create object")
    for record_id in sorted(design.methodcalls):
        add("methodcall", record_id, "Method call")
    for record_id in sorted(design.messages):
        add("message", record_id, "Message")
    for record_id in sorted(design.extmedia):
        add("extmedia", record_id, "External media")
    for record_id in sorted(design.objects):
        add("object", record_id, "Object")
    for record_id in sorted(design.texts):
        add("text", record_id, "Text")
    for record_id in sorted(design.images):
        add("image", record_id, "Image set")
    return tuple(records)


@dataclass(frozen=True)
class RowTrace:
    """Lifecycle classification and source origin of one generated CSV row."""
    lifecycle: str
    origin: str


def trace_generated_row(studio: StudioProject, table: str, columns: tuple[str, ...], values: tuple[str, ...]) -> RowTrace:
    """Classify a generated row and trace it back to the source article(s) or design owner.

    Pure projection of the authoritative StudioProject; composite keys (article/metatype to type) are matched on
    manufacturer + series + identifier, never on the identifier alone.
    """
    row = dict(zip(columns, values))
    record_id = values[0] if values else ""
    lifecycle = record_lifecycle(studio.design, table, record_id)

    def describe(article) -> str:
        return f"{article.source.value.upper()} article {article.manufacturer}/{article.series}/{article.source_id}"

    if table in ("article2type", "metatype2type"):
        mfr_col, series_col, id_col = (("ManufacturerID", "SeriesID", "ArticleID") if table == "article2type"
                                       else ("Manufacturer", "Series", "MetatypeID"))
        wanted = (row.get(mfr_col, ""), row.get(series_col, ""), row.get(id_col, ""))
        for article in studio.project.articles.values():
            if (article.manufacturer, article.series, article.source_id) == wanted:
                return RowTrace("project-specific", f"{describe(article)} bound to {row.get('TypeID', '')}")
        return RowTrace("project-specific", "No matching source article in the project")
    if table == "type":
        oap_type = next((t for t in studio.project.types if t.name == record_id), None)
        if oap_type is not None:
            names = [describe(studio.project.articles[b.article]) for b in oap_type.bindings
                     if b.article in studio.project.articles]
            return RowTrace(lifecycle, "; ".join(names) if names else "OAP type without source articles")
    if table == "interactor":
        owners = sorted(t for t, ids in studio.design.type_interactors.items() if record_id in ids)
        if owners:
            return RowTrace(lifecycle, "Design record assigned to type " + ", ".join(owners))
    return RowTrace(lifecycle, "Design record of the OAP project")
