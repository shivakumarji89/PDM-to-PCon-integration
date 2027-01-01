"""Read an existing OCD MDB into a structured, maintenance-friendly model.

This service deliberately sits *above* :class:`MDBService`.  MDBService remains
our only low-level MDB I/O gateway; this module owns only the domain-level
selection, normalization, and relationship indexing needed by Maintenance and
future Metatype work.

The reader is intentionally non-mutating.  It never writes to the MDB and it
keeps pricing out of the generic structural read path.  Price data can be read
explicitly through ``include_prices`` so callers do not accidentally treat
pricing as ordinary product structure.
"""
from __future__ import annotations
from core.cancellation import checkpoint

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable
from datetime import datetime, timedelta

from models.article import Article
from models.engineering_class import ClassPropertyAssignment, ClassValue, EngineeringClass
from models.product import Product
from models.property import Property
from models.property_value import PropertyValue
from models.price_list import PriceList
from models.price_record import PriceRecord
from models.relation_object import RelationObject
from models.snapshot import Snapshot
from models.text_block import TextBlock
from models.value_table import ValueCombinationTable

from services.price_update_service import PriceUpdateService
from services.mdb_source_data import KEY as MDB_SOURCE_KEY, read_mdb_source, roundings_by_id
from services.base_service import BaseService
from services.mdb_classification_service import MdbClassificationService


# Product/engineering tables already used by OcdExportService.  Keep this list
# centralized so Maintenance and Metatype consume the same structural scope.
STRUCTURAL_TABLES: tuple[str, ...] = (
    "tCOMd_Text",
    "tCOMd_RelObj",
    "tCOMd_Relation",
    "tCOMd_CodeScheme",
    "tCOMd_Class",
    "tCOMd_Property",
    "tCOMd_PropValue",
    "tCOMd_Article",
    "tCOMd_ArticleClass",
    "tCOMd_ArtBase",
    "tCOMd_RelObjRel",
    "tCOMd_Table",
    "tCOMd_TableColumn",
    "tCOMd_TableLine",
)

PRICE_TABLES: tuple[str, ...] = (
    "tCOMd_PriceList2",
    "tCOMd_Price",
    "tCOMd_GlobalPrice",
)

PACKAGE_TABLES: tuple[str, ...] = (
    "tCOMd_Package",
    "tCOMd_ComGroup",
)

# Tables that can hold 100k+ rows in a full catalogue (Catalogue MDB: PropValue ~149k,
# Text ~127k, Price ~649k, GlobalPrice ~461k).  Each is read in its own bridge process.
HEAVY_TABLES = frozenset({
    "tCOMd_Text", "tCOMd_PropValue", "tCOMd_Price", "tCOMd_GlobalPrice",
})

READABLE_TABLES = frozenset(PACKAGE_TABLES + STRUCTURAL_TABLES + PRICE_TABLES)


@dataclass(frozen=True)
class MdbTableData:
    """Rows read from one MDB table."""

    name: str
    rows: tuple[dict[str, Any], ...] = ()

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def columns(self) -> tuple[str, ...]:
        if not self.rows:
            return ()
        # Preserve the column order returned by Access for stable diagnostics.
        return tuple(self.rows[0].keys())


@dataclass
class MdbPackageData:
    """Non-mutating structural snapshot of an existing OCD MDB."""

    path: str
    package: dict[str, Any] | None = None
    com_group: dict[str, Any] | None = None
    tables: dict[str, MdbTableData] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: Rows of caller-supplied ``extra_queries`` (see :meth:`MdbReverseEngineeringService.read`).
    extras: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def table_counts(self) -> dict[str, int]:
        return {name: table.count for name, table in self.tables.items()}

    def rows(self, table: str) -> tuple[dict[str, Any], ...]:
        data = self.tables.get(table)
        return data.rows if data else ()

    def first(self, table: str) -> dict[str, Any] | None:
        rows = self.rows(table)
        return rows[0] if rows else None


class MdbReverseEngineeringService(BaseService):
    """Read and normalize an existing OCD MDB without modifying it.

    The service uses ``context.mdb_service`` for every database operation.  It
    therefore does not introduce another OLEDB/PowerShell connection or another
    MDB abstraction.
    """

    @staticmethod
    def _read_batches(table_names: Iterable[str]) -> list[tuple[str, ...]]:
        """Group tables into bridge batches: each heavy table alone, the rest together."""
        names = tuple(table_names)
        light = tuple(name for name in names if name not in HEAVY_TABLES)
        heavy = tuple((name,) for name in names if name in HEAVY_TABLES)
        return ([light] if light else []) + list(heavy)

    def read(
        self,
        mdb_path: str | Path,
        *,
        include_prices: bool = False,
        tables: Iterable[str] | None = None,
        extra_queries: dict[str, str] | None = None,
    ) -> MdbPackageData:
        """Read the selected OCD tables from ``mdb_path``.

        By default only package metadata and structural/engineering tables are
        loaded.  Pricing is opt-in because it has its own maintenance pipeline.
        ``tables`` may narrow the read to a specific allow-listed set.
        ``extra_queries`` ({name: SELECT}) are run inside the first (light) bridge batch, so a caller
        needing a few more small lookups does not pay another bridge launch; their rows land in
        ``MdbPackageData.extras``.
        """
        path = Path(mdb_path)
        result = MdbPackageData(path=str(path))

        if not path.is_file():
            result.notes.append(f"MDB not found: {path}")
            return result

        requested = tuple(tables) if tables is not None else (
            STRUCTURAL_TABLES + (PRICE_TABLES if include_prices else ())
        )
        invalid = [table for table in requested if table not in READABLE_TABLES]
        if invalid:
            raise ValueError(f"Unsupported MDB table(s): {', '.join(invalid)}")

        # Read the requested scope in a few bridge batches.  Each batch is its own
        # 32-bit PowerShell process, so its rows are released when it exits; one
        # batch over a large catalogue exhausts that process's address space.
        # The bridge is comparatively expensive to start, so the many small
        # tables still share one batch and only the heavy tables get their own.
        table_names = tuple(dict.fromkeys(("tCOMd_Package", "tCOMd_ComGroup") + tuple(requested)))
        rows_by_table: dict[str, list[dict[str, Any]]] = {}
        extra_queries = dict(extra_queries or {})
        for index, batch in enumerate(self._read_batches(table_names)):
            checkpoint()
            queries = {table: f"SELECT * FROM [{table}]" for table in batch}
            if index == 0 and extra_queries:
                # Prefixed so an extra name can never shadow a table name.
                queries.update({f"__extra__:{name}": sql for name, sql in extra_queries.items()})
            rows_by_table.update(self.context.mdb_service.read_tables(path, queries))
        checkpoint()
        for name in extra_queries:
            result.extras[name] = rows_by_table.pop(f"__extra__:{name}", [])

        package_rows = rows_by_table.get("tCOMd_Package", [])
        group_rows = rows_by_table.get("tCOMd_ComGroup", [])
        result.package = package_rows[0] if package_rows else None
        # The package's own product line; a template can hold other lines too.
        wanted = str((result.package or {}).get("com_ComGroupID"))
        result.com_group = next(
            (g for g in group_rows if str(g.get("com_ComGroupID")) == wanted),
            group_rows[0] if group_rows else None)

        if result.package is None:
            result.notes.append("tCOMd_Package is empty.")
        if result.com_group is None:
            result.notes.append("tCOMd_ComGroup is empty.")

        for table in requested:
            checkpoint()
            result.tables[table] = MdbTableData(
                name=table,
                rows=tuple(rows_by_table.get(table, [])),
            )

        return result

    def import_snapshot(self, data: MdbPackageData) -> Snapshot:
        """Map an extracted OCD MDB into the same Snapshot consumed by all workflows."""
        checkpoint()
        package = data.package or {}
        program = str(package.get("reg_ProgramCode") or "").strip()
        label = str(package.get("reg_ProgramLabel") or "").strip()
        product = Product(
            id=f"mdb:package:{package.get('com_PackageID', program)}",
            code=program,
            name=label or program,
            description=label,
            range_name=program,
            status="MDB",
        )
        snapshot = Snapshot(product=product)
        snapshot.metadata.source = "MDB"
        snapshot.metadata.product_code = program
        snapshot.metadata.notes = f"Imported from {data.path}"

        # Engineering Context identity comes from this MDB itself, so it is populated without PDM.
        # Only values the MDB actually stores are set; anything absent keeps the snapshot default.
        if label:
            snapshot.generation_program_label = label
        material_mf = str(package.get("com_MaterialMF") or "").strip()
        material_pk = str(package.get("com_MaterialPK") or "").strip()
        if material_mf and material_pk:
            snapshot.material_manufacturer_code = material_mf
            snapshot.material_package_code = material_pk
        # Use the same package -> ComGroup -> Manufacturer resolver as every
        # export workflow; do not maintain a second interpretation of MDB schema.
        try:
            from services.mdb_manufacturer import resolve_package_manufacturer
            resolved = resolve_package_manufacturer(
                self.context.mdb_service, data.path,
                [package] if package else [],
                [data.com_group] if data.com_group else [],
                sole_package_fallback=True,
            )
            if resolved.manufacturer_code:
                snapshot.export_manufacturer_override = resolved.manufacturer_code
        except Exception:
            # Reverse engineering still imports the rest of the MDB when an
            # optional manufacturer link is absent or malformed.
            pass

        # Discover every language column exposed by this MDB instead of
        # assuming the legacy four-language set. Access returns the actual
        # columns through the shared MDB reader, so no language list is hard-coded.
        text_rows = data.rows("tCOMd_Text")
        language_columns = {
            str(column)[len("com_Text_1_"):].strip().lower(): str(column)
            for row in text_rows
            for column in row.keys()
            if str(column).lower().startswith("com_text_1_")
            and str(column)[len("com_Text_1_"):].strip()
        }
        text_by_id: dict[str, TextBlock] = {}
        for row in text_rows:
            checkpoint()
            tid = str(row.get("com_TextID") or "")
            if not tid:
                continue
            type_code = str(row.get("com_TextTypeCode") or "").strip()
            translations = {
                language: str(row.get(column) or "")
                for language, column in language_columns.items()
            }
            text_by_id[tid] = TextBlock(
                name=str(row.get("com_TextName") or ""),
                type_code=type_code,
                de=translations.get("de", ""),
                en=translations.get("en", ""),
                fr=translations.get("fr", ""),
                nl=translations.get("nl", ""),
                translations=translations,
            )
        snapshot.text_blocks = list(text_by_id.values())
        # MDB texts are named freely: a Text refresh must never drop them.
        snapshot.workflow_state["keep_imported_texts"] = {"enabled": True}
        # id -> name of the MDB's price texts, so article upcharge links can be checked
        # against the option-id naming rule. Persisted with the snapshot.
        snapshot.price_text_names_by_id = {
            tid: block.name for tid, block in text_by_id.items()
            if (block.type_code or "").lower() == "price"
        }

        class_by_mdb: dict[str, EngineeringClass] = {}
        for row in data.rows("tCOMd_Class"):
            checkpoint()
            cid = str(row.get("com_ClassID") or "")
            name = str(row.get("com_ClassName") or "").strip()
            if not cid or not name:
                continue
            cls = EngineeringClass(id=f"mdb:class:{cid}", name=name)
            class_by_mdb[cid] = cls
            snapshot.engineering.classes.append(cls)

        prop_by_mdb: dict[str, Property] = {}
        class_type_votes: dict[str, dict[str, int]] = {}
        for row in data.rows("tCOMd_Property"):
            checkpoint()
            pid = str(row.get("com_PropertyID") or "")
            name = str(row.get("com_PropName") or "").strip()
            if not pid or not name:
                continue
            prop = Property(
                id=f"mdb:property:{pid}",
                code=name,
                name=name,
                data_type=str(row.get("com_PropTypeCode") or ""),
                display_order=int(row.get("com_PropPosition") or 0),
            )
            prop_by_mdb[pid] = prop
            snapshot.properties.append(prop)
            cls = class_by_mdb.get(str(row.get("com_ClassID") or ""))
            if cls is not None:
                scope = str(row.get("com_PropScopeCode") or "").upper()
                text = text_by_id.get(str(row.get("com_TextID") or ""))
                if text is not None:
                    suggested_type = MdbClassificationService.suggest_from_description(text.en)
                    votes = class_type_votes.setdefault(str(cls.id), {})
                    votes[suggested_type] = votes.get(suggested_type, 0) + 1
                cls.properties.append(ClassPropertyAssignment(
                    property_id=prop.id or "",
                    property_name=prop.name,
                    width=int(row.get("com_PropDigits") or 0),
                    placement=max(0, int(row.get("com_PropPosition") or 100) - 100),
                    type=(str(row.get("com_PropTypeCode") or "C")[:1] or "C"),
                    usage="Graphic" if scope == "RG" else "Configuration",
                    text_block=text.name if text else "",
                ))

        # A class can contain several properties; use the most common linked
        # English Text-block description. Ties and missing descriptions default
        # to Misc, so classification never depends on class-name guesses.
        for class_id, votes in class_type_votes.items():
            highest = max(votes.values())
            winners = [kind for kind, count in votes.items() if count == highest]
            snapshot.mdb_class_types[class_id] = winners[0] if len(winners) == 1 else "Misc"
        for cls in snapshot.engineering.classes:
            snapshot.mdb_class_types.setdefault(str(cls.id), "Misc")

        value_by_mdb: dict[str, PropertyValue] = {}
        for row in data.rows("tCOMd_PropValue"):
            checkpoint()
            vid = str(row.get("com_ValueID") or "")
            parent = str(row.get("com_PropertyID") or "")
            if not vid or parent not in prop_by_mdb:
                continue
            text = text_by_id.get(str(row.get("com_TextID") or ""))
            code = str(row.get("com_PropValueFrom") or "").strip()
            value_text = (text.en if text else "") or (text.de if text else "") or code
            value = PropertyValue(
                id=f"mdb:value:{vid}",
                property_id=prop_by_mdb[parent].id,
                value=value_text,
                code=code,
                display_order=int(row.get("com_PropValPosition") or 0),
            )
            value_by_mdb[vid] = value
            prop_by_mdb[parent].values.append(value)
            snapshot.property_values.append(value)

        for cls in snapshot.engineering.classes:
            for assignment in cls.properties:
                prop = next((p for p in snapshot.properties if p.id == assignment.property_id), None)
                assignment.values = [
                    ClassValue(value_id=str(v.id or ""), code=v.code or "",
                               value=v.value or "", source="mdb")
                    for v in (prop.values if prop else [])
                ]

        # Repository code schemes define how each base article's variant code
        # is assembled. Keep the source definition in the Snapshot so later
        # permutation generation never needs to reopen the MDB.
        for row in data.rows("tCOMd_CodeScheme"):
            checkpoint()
            scheme_id = str(row.get("com_CodeSchemeID") or "").strip()
            if not scheme_id:
                continue
            snapshot.code_schemes[scheme_id] = {
                "name": str(row.get("com_CodeSchemeName") or "").strip(),
                "body": str(row.get("com_CodeSchemeBody") or "").strip(),
            }

        article_by_mdb: dict[str, Article] = {}
        for row in data.rows("tCOMd_Article"):
            checkpoint()
            aid = str(row.get("com_ArticleID") or "")
            code = str(row.get("com_ArticleCode") or "").strip()
            if not aid or not code:
                continue
            short = text_by_id.get(str(row.get("com_ShortTextID") or ""))
            long = text_by_id.get(str(row.get("com_LongTextID") or ""))
            article = Article(
                id=f"mdb:article:{aid}", product_id=product.id, code=code,
                name=(short.en if short else "") or code,
                description=(long.en if long else "") or (short.en if short else ""),
                source="MDB",
            )
            article_by_mdb[aid] = article
            snapshot.articles.append(article)
            product.articles.append(article)
            if short is not None:
                snapshot.article_short_texts[article.id] = dict(short.translations or {})
            if long is not None:
                snapshot.article_long_texts[article.id] = dict(long.translations or {})
            scheme_id = str(row.get("com_CodeSchemeID") or "").strip()
            if scheme_id:
                snapshot.article_code_scheme_ids[article.id] = scheme_id

        # Base Article -> PropertyClass membership is the other half of the
        # repository configuration model. Keep every ArticleClass link; the
        # permutation builder uses the linked class properties as dimensions.
        for row in data.rows("tCOMd_ArticleClass"):
            checkpoint()
            article_row_id = str(row.get("com_ArticleID") or "").strip()
            class_row_id = str(row.get("com_ClassID") or "").strip()
            if article_row_id.endswith(".0"):
                article_row_id = article_row_id[:-2]
            if class_row_id.endswith(".0"):
                class_row_id = class_row_id[:-2]
            if article_row_id and class_row_id:
                article_key = f"mdb:article:{article_row_id}"
                class_key = f"mdb:class:{class_row_id}"
                snapshot.article_class_ids.setdefault(article_key, []).append(class_key)

        # Resolve the MDB relationship chain strictly through stored IDs.
        #
        #   tCOMd_RelObj.com_RelObjID
        #       -> tCOMd_RelObjRel.com_RelObjID
        #       -> tCOMd_RelObjRel.com_RelationID
        #       -> tCOMd_Relation.com_RelationID
        #
        # Property/value bindings use their own RelObjID foreign key:
        #
        #   tCOMd_Property.com_RelObjID  -> tCOMd_RelObj.com_RelObjID
        #   tCOMd_PropValue.com_RelObjID -> tCOMd_RelObj.com_RelObjID
        #
        # Never assume RelObjID == RelationID. Keep every RelObjRel row so
        # multiple relation links on one relation object are not lost.
        def _mdb_id(value: Any) -> str:
            if value is None:
                return ""
            text = str(value).strip()
            if not text:
                return ""
            # Access/ADO may expose an integer key as 125.0.
            if text.endswith(".0"):
                try:
                    return str(int(float(text)))
                except (TypeError, ValueError):
                    pass
            return text

        relation_by_id = {
            _mdb_id(r.get("com_RelationID")): r
            for r in data.rows("tCOMd_Relation")
            if _mdb_id(r.get("com_RelationID"))
        }
        relobj_by_id = {
            _mdb_id(r.get("com_RelObjID")): r
            for r in data.rows("tCOMd_RelObj")
            if _mdb_id(r.get("com_RelObjID"))
        }

        relmeta_by_obj: dict[str, list[dict[str, Any]]] = {}
        for row in data.rows("tCOMd_RelObjRel"):
            checkpoint()
            obj_id = _mdb_id(row.get("com_RelObjID"))
            relation_id = _mdb_id(row.get("com_RelationID"))
            if not obj_id or not relation_id:
                continue
            relmeta_by_obj.setdefault(obj_id, []).append(row)

        prop_relobj: dict[str, list[str]] = {}
        for row in data.rows("tCOMd_Property"):
            obj_id = _mdb_id(row.get("com_RelObjID"))
            prop_id = _mdb_id(row.get("com_PropertyID"))
            if obj_id and prop_id:
                prop_relobj.setdefault(obj_id, []).append(prop_id)

        value_relobj: dict[str, list[str]] = {}
        for row in data.rows("tCOMd_PropValue"):
            obj_id = _mdb_id(row.get("com_RelObjID"))
            value_id = _mdb_id(row.get("com_ValueID"))
            if obj_id and value_id:
                value_relobj.setdefault(obj_id, []).append(value_id)

        # Article / ArticleClass bindings use their own RelObjID foreign key:
        #
        #   tCOMd_Article.com_RelObjID      -> tCOMd_RelObj.com_RelObjID
        #   tCOMd_ArticleClass.com_RelObjID -> tCOMd_RelObj.com_RelObjID
        #
        # Kept by article code / (article code, class name) - the identities the
        # exporters write - so a shared relation object stays shared.
        code_by_article = {
            _mdb_id(key): article.code for key, article in article_by_mdb.items()
        }
        name_by_class = {_mdb_id(key): cls.name for key, cls in class_by_mdb.items()}
        article_relobj: dict[str, list[str]] = {}
        for row in data.rows("tCOMd_Article"):
            obj_id = _mdb_id(row.get("com_RelObjID"))
            code = code_by_article.get(_mdb_id(row.get("com_ArticleID")))
            if obj_id and code:
                article_relobj.setdefault(obj_id, []).append(code)
        articleclass_relobj: dict[str, list[tuple[str, str]]] = {}
        for row in data.rows("tCOMd_ArticleClass"):
            obj_id = _mdb_id(row.get("com_RelObjID"))
            code = code_by_article.get(_mdb_id(row.get("com_ArticleID")))
            class_name = name_by_class.get(_mdb_id(row.get("com_ClassID")))
            if obj_id and code and class_name:
                articleclass_relobj.setdefault(obj_id, []).append((code, class_name))

        for obj_id, obj_row in relobj_by_id.items():
            property_mdb_ids = prop_relobj.get(obj_id, [])
            value_mdb_ids = value_relobj.get(obj_id, [])
            property_bindings = list(dict.fromkeys(
                prop_by_mdb[pid].id for pid in property_mdb_ids
                if pid in prop_by_mdb
            ))
            value_bindings = list(dict.fromkeys(
                value_by_mdb[vid].id for vid in value_mdb_ids
                if vid in value_by_mdb
            ))

            # An Article's own RelObjID is an explicit repository-level binding
            # to the values carried by that article. Preserve those links in the
            # same Snapshot index used by the PDM importer; OBX feature
            # serialization can then distinguish article values from the wider
            # class catalogue. Class-scoped RelObjIDs are deliberately not
            # treated as article membership here.
            if value_bindings:
                article_by_code = {
                    str(article.code or "").strip(): article
                    for article in article_by_mdb.values()
                }
                for article_code in article_relobj.get(obj_id, []):
                    article = article_by_code.get(str(article_code or "").strip())
                    if article is None:
                        continue
                    linked_values = snapshot.article_property_value_ids.setdefault(
                        str(article.id or ""), []
                    )
                    for value_id in value_bindings:
                        if value_id not in linked_values:
                            linked_values.append(value_id)

            for meta in relmeta_by_obj.get(obj_id, []):
                relation_id = _mdb_id(meta.get("com_RelationID"))
                rel = relation_by_id.get(relation_id)
                if rel is None:
                    continue

                snapshot.relation_objects.append(RelationObject(
                    name=str(obj_row.get("com_RelObjName") or ""),
                    type_code=str(meta.get("com_RelObjTypeCode") or "1"),
                    domain=str(meta.get("com_RelObjDomainCode") or "C"),
                    order=int(meta.get("com_RelationOrder") or 100),
                    body=str(rel.get("com_RelationBody") or ""),
                    property_id=property_bindings[0] if property_bindings else "",
                    value_id=value_bindings[0] if value_bindings else "",
                    property_ids=property_bindings,
                    value_ids=value_bindings,
                    rel_obj_id=obj_id,
                    relation_id=relation_id,
                    relation_name=str(rel.get("com_RelationName") or ""),
                    article_codes=list(dict.fromkeys(article_relobj.get(obj_id, []))),
                    article_classes=list(dict.fromkeys(articleclass_relobj.get(obj_id, []))),
                ))

        # Repository value-combination tables are persisted validity
        # constraints. Import them so TABLE() relations can be evaluated offline.
        table_rows = {
            str(row.get("com_TableID") or ""): row
            for row in data.rows("tCOMd_Table")
            if str(row.get("com_TableID") or "")
        }
        column_rows = {
            str(row.get("com_TableColumnID") or ""): row
            for row in data.rows("tCOMd_TableColumn")
            if str(row.get("com_TableColumnID") or "")
        }
        grouped_lines = {}
        for row in data.rows("tCOMd_TableLine"):
            checkpoint()
            column = column_rows.get(str(row.get("com_TableColumnID") or ""))
            if column is None:
                continue
            table_id = str(column.get("com_TableID") or "")
            line_nr = str(row.get("com_TableLineNr") or "")
            name = str(column.get("com_ColumnName") or "").strip()
            value = str(row.get("com_TableLineValue") or "").strip()
            if not table_id or not line_nr or not name:
                continue
            grouped_lines.setdefault((table_id, line_nr), {}).setdefault(name, []).append(value)

        for table_id, table_row in table_rows.items():
            checkpoint()
            name = str(table_row.get("com_TableName") or "").strip()
            if not name:
                continue
            columns = [
                str(row.get("com_ColumnName") or "").strip()
                for row in column_rows.values()
                if str(row.get("com_TableID") or "") == table_id
                and str(row.get("com_ColumnName") or "").strip()
            ]
            lines = [
                {
                    column: values[0] if len(values) == 1 else list(values)
                    for column, values in cells.items()
                }
                for (tid, _line_nr), cells in sorted(grouped_lines.items())
                if tid == table_id
            ]
            snapshot.value_tables.append(
                ValueCombinationTable(
                    name=name,
                    property_names=columns,
                    lines=lines,
                )
            )

        # ArtBase is the MDB's base-article restriction model. Keep it in
        # Snapshot so the existing Review/engineering workflows can consume the
        # same base -> property -> value restriction information.
        value_by_code: dict[tuple[str, str], str] = {}
        for value in snapshot.property_values:
            value_by_code[(str(value.property_id), value.code)] = str(value.id or "")
        for row in data.rows("tCOMd_ArtBase"):
            checkpoint()
            article_row_id = str(row.get("com_ArticleID") or "")
            article = article_by_mdb.get(article_row_id)
            if article is None:
                continue
            class_name = str(row.get("com_ClassName") or "")
            prop_name = str(row.get("com_PropName") or "").strip()
            code = str(row.get("com_PropValue") or "").strip()
            prop = next(
                (p for p in snapshot.properties
                 if p.name == prop_name or p.code == prop_name),
                None,
            )
            if prop is None:
                # ArtBase property names are normalized identifiers; compare
                # case-insensitively only as a mapping aid, never inventing a property.
                prop = next(
                    (p for p in snapshot.properties
                     if p.name.casefold() == prop_name.casefold()
                     or p.code.casefold() == prop_name.casefold()),
                    None,
                )
            if prop is None:
                continue
            value_id = value_by_code.get((str(prop.id), code), "")
            if not value_id:
                continue
            snapshot.art_base.setdefault(article.code, {}).setdefault(
                str(prop.id), []
            ).append(value_id)

        for row in data.rows("tCOMd_PriceList2"):
            checkpoint()
            snapshot.price_lists.append(PriceList(
                id=str(row.get("com_PriceListID") or ""),
                label=str(row.get("com_PriceListLabel") or ""),
                currency=str(row.get("sys_ISOCurrencyCode") or ""),
                date_from=self._mdb_date(row.get("com_PriceValidFrom")),
                date_to=self._mdb_date(row.get("com_PriceValidTo")),
            ))
        article_code_by_id = {aid: article.code for aid, article in article_by_mdb.items()}
        rounding_names = (
            roundings_by_id(self.context.mdb_service, data.path)
            if any(row.get("com_RoundingID")
                   for table in ("tCOMd_Price", "tCOMd_GlobalPrice") for row in data.rows(table))
            else {})
        for row in data.rows("tCOMd_Price"):
            checkpoint()
            snapshot.price_records.append(PriceRecord(
                is_global=False,
                article_code=article_code_by_id.get(str(row.get("com_ArticleID") or ""), ""),
                variant_condition=str(row.get("com_VariantCondition") or ""),
                level=str(row.get("com_PriceLevelCode") or "B"),
                value=float(row.get("com_PriceValue") or 0),
                currency=str(row.get("sys_ISOCurrencyCode") or ""),
                valid_from=self._mdb_date(row.get("com_PriceValidFrom")),
                valid_to=self._mdb_date(row.get("com_PriceValidTo")),
                text_id=str(row.get("com_TextID") or ""),
                price_list_id=str(row.get("com_PriceListID") or ""),
                rounding=rounding_names.get(str(row.get("com_RoundingID")), ""),
            ))
        for row in data.rows("tCOMd_GlobalPrice"):
            checkpoint()
            snapshot.price_records.append(PriceRecord(
                is_global=True,
                variant_condition=str(row.get("com_VariantCondition") or ""),
                level=str(row.get("com_PriceLevelCode") or "B"),
                value=float(row.get("com_PriceValue") or 0),
                currency=str(row.get("sys_ISOCurrencyCode") or ""),
                valid_from=self._mdb_date(row.get("com_PriceValidFrom")),
                valid_to=self._mdb_date(row.get("com_PriceValidTo")),
                text_id=str(row.get("com_TextID") or ""),
                price_list_id=str(row.get("com_PriceListID") or ""),
                rounding=rounding_names.get(str(row.get("com_RoundingID")), ""),
            ))
        # MDB structures with no engineering field (series, code schemes, classification, ...).
        try:
            snapshot.workflow_state[MDB_SOURCE_KEY] = read_mdb_source(self.context.mdb_service, data.path)
        except Exception as exc:  # the engineering import still succeeds without them
            snapshot.metadata.notes += f" Source structures not read: {exc}"
        # Recover the reserved grouping metadata before returning the ordinary
        # engineering snapshot. These rows are transport metadata, not product
        # Articles, Classes, Properties or Values.
        metadata_code = "__MK_METADATA__"
        metadata_article_ids = {
            str(row.get("com_ArticleID") or "")
            for row in data.rows("tCOMd_Article")
            if str(row.get("com_ArticleCode") or "").strip().casefold() == metadata_code.casefold()
        }
        metadata_class_ids = {
            str(row.get("com_ClassID") or "")
            for row in data.rows("tCOMd_Class")
            if str(row.get("com_ClassName") or "").strip().casefold() == metadata_code.casefold()
        }
        metadata_property_ids = {
            str(row.get("com_PropertyID") or "")
            for row in data.rows("tCOMd_Property")
            if str(row.get("com_ClassID") or "") in metadata_class_ids
        }
        recovered_groups: dict[str, list[str]] = {}
        for row in data.rows("tCOMd_Property"):
            property_id = str(row.get("com_PropertyID") or "")
            if property_id not in metadata_property_ids:
                continue
            property_name = str(row.get("com_PropInfoPicPrefix") or row.get("com_PropName") or "").strip()
            if not property_name:
                continue
            codes = sorted({
                str(value_row.get("com_PropValueFrom") or "").strip()
                for value_row in data.rows("tCOMd_PropValue")
                if str(value_row.get("com_PropertyID") or "") == property_id
                and str(value_row.get("com_PropValueFrom") or "").strip()
            }, key=lambda value: (value.casefold(), value))
            recovered_groups[property_name] = codes
        snapshot.grouping_metadata = recovered_groups

        # Strip reserved metadata rows from the normal MDB engineering model.
        metadata_class_keys = {f"mdb:class:{value}" for value in metadata_class_ids}
        metadata_property_keys = {f"mdb:property:{value}" for value in metadata_property_ids}
        metadata_value_keys = {
            f"mdb:value:{row.get('com_ValueID')}"
            for row in data.rows("tCOMd_PropValue")
            if str(row.get("com_PropertyID") or "") in metadata_property_ids
        }
        metadata_article_keys = {f"mdb:article:{value}" for value in metadata_article_ids}
        snapshot.engineering.classes = [
            cls for cls in snapshot.engineering.classes
            if str(cls.id or "") not in metadata_class_keys
        ]
        snapshot.properties = [
            prop for prop in snapshot.properties
            if str(prop.id or "") not in metadata_property_keys
        ]
        snapshot.property_values = [
            value for value in snapshot.property_values
            if str(value.id or "") not in metadata_value_keys
        ]
        snapshot.articles = [
            article for article in snapshot.articles
            if str(article.id or "") not in metadata_article_keys
        ]
        product.articles = [
            article for article in product.articles
            if str(article.id or "") not in metadata_article_keys
        ]
        for article_key in metadata_article_keys:
            snapshot.article_class_ids.pop(article_key, None)
            snapshot.article_code_scheme_ids.pop(article_key, None)

        return snapshot

    @staticmethod
    def _mdb_date(value: Any) -> str:
        """The stored calendar day (the bridge serialises local midnight as UTC)."""
        return PriceUpdateService._bridge_ymd(value)

    def read_table(self, mdb_path: str | Path, table: str) -> MdbTableData:
        """Read one allow-listed table through the shared MDB service."""
        self._validate_table(table)
        rows = self._read(Path(mdb_path), table)
        return MdbTableData(name=table, rows=tuple(rows))

    def inspect_schema(self, mdb_path: str | Path, table: str) -> tuple[str, ...]:
        """Return the columns present in a live MDB table.

        This is intentionally implemented as ``SELECT TOP 1 *`` rather than a
        second schema/ADO abstraction, keeping all MDB access in MDBService.
        Empty tables cannot expose columns through the current MDBService API;
        in that case an empty tuple is returned.
        """
        return self.read_table(mdb_path, table).columns

    def table_counts(
        self,
        mdb_path: str | Path,
        *,
        include_prices: bool = False,
    ) -> dict[str, int]:
        """Return row counts using the same structural scope as ``read``."""
        data = self.read(mdb_path, include_prices=include_prices)
        return data.table_counts

    def _read(self, path: Path, table: str) -> list[dict[str, Any]]:
        self._validate_table(table)
        # Table names are constants from READABLE_TABLES, never user-supplied
        # SQL fragments.  Brackets protect Access identifiers safely.
        return self.context.mdb_service.read_table(
            path,
            f"SELECT * FROM [{table}]",
        )

    @staticmethod
    def _validate_table(table: str) -> None:
        if table not in READABLE_TABLES:
            raise ValueError(f"Unsupported MDB table: {table}")
