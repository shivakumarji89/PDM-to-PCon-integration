"""XOCD (Extended OFML Commercial Data) CSV exporter.

Writes a snapshot's engineering data as an XOCD CSV package - the format the
pCon.creator "OCD Import" module consumes to build a workspace. Unlike the
direct-MDB writer, XOCD is:

* **CSV**, semicolon-delimited, CRLF, positional (no header) - matching the OCD
  ``<name>_tbl.csv`` convention the app already uses;
* **name-keyed** - the article -> class -> property -> value chain is keyed by
  ``Program`` (series) + article code + class/property/value names, so the
  import module assigns internal ids. Only ``RelObjID`` is numeric;
* **multi-series** - every table's first field is the ``Program`` (series) key,
  so one package (one SVN folder) holds every series. Export is a per-series
  **upsert**: rows for the exported series are replaced, other series are kept.

Writes the product package: registry, structural tables, text, relations, code schemes,
value-combination tables and - when the snapshot carries price records - price lists and prices.
Property classification (``xocd_classification``) and property groups (``xocd_propertygroup``,
``xocd_article2propgroup``) are written EMPTY: the Workbench holds no ECLASS/UNSPSC data and no property
groups, and the MDB ``__MK_METADATA__`` grouping rows encode product-range membership, not property
groups, so nothing may be derived from them (see docs/03_Workflows/XOCD_Export_Parity.md).
"""
from __future__ import annotations

import copy
import csv
import io
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.export_readiness import (
    ERROR, WARNING, ExportFinding, relation_object_key, resolve_entity_bindings,
)
from services.engineering.exported_value_codes import collect_value_bindings, scoped_value_resolver
from models.property_value import normalize_value_code
from models.relation_object import entry_name_of, suggest_object_name
from models.snapshot import Snapshot
from services.base_service import BaseService
from services.class_creation_preflight import check_class_names, required_digits
from services.class_export_selection import export_enabled_classes
from services.export_foundation import (
    property_squash, reads_unknown_property,
    art_base_for_export, class_links_by_base, classes_for_base, is_native_identifier,
    relation_binding_error, value_text_names,
)
from services.mdb_source_data import by_code, source_of
from services.engineering.engineering_reduction_service import collapse_duplicate_values
from services.engineering.engineering_text_service import text_block_name

#: OCD CSV dialect: semicolon-delimited, CRLF, minimal quoting.
_DELIM = ";"
_LINEEND = "\r\n"
#: OCD mandates ISO-8859-1 (Latin-1) as the CSV character set (spec 1.1).
_ENCODING = "latin-1"

#: Broad "always valid" OCD date range (YYYYMMDD) for NOT-NULL validity fields
#: when the source carries none.
_DATE_MIN = "20200101"
_DATE_MAX = "99991231"

#: OFML manufacturer code used by Herman Miller material and article data.
_MANUFACTURER_ID = "hmx"

#: Text-block type code -> XOCD description file. OCD models options as
#: properties, so option text folds into the property text files.
_TEXT_FILES = {
    "artshort": "xocd_artshorttext.csv",
    "artlong": "xocd_artlongtext.csv",
    "propclass": "xocd_propclasstext.csv",
    "property": "xocd_propertytext.csv",
    "propvalue": "xocd_propvaluetext.csv",
    "option": "xocd_propertytext.csv",
    "optionvalue": "xocd_propvaluetext.csv",
    "price": "xocd_pricetext.csv",
    "propgroup": "xocd_propgrouptext.csv",
}

#: Max characters per ``TextLine`` (XOCD description tables) / ``CodeBlock``.
_TEXT_LINE_MAX = 80
_CODE_BLOCK_MAX = 255


# XOCD 4.3.2 field limits (section 3.1 / 3.2): SeriesID / Program_ID 16, class Name 50.
_SERIES_ID_MAX = 16
_SERIES_ID_OK = re.compile(r"[A-Z0-9_]+")
_MANUFACTURER_ID_MAX = 16
#: Keywords XOCD 4.3.2 section 2.1 forbids for the series key (OFML language + Windows file system).
#: Price files omitted when the export has no applicable price data (XOCD 4.3.2 footnote 14: "can be
#: omitted, if the data is provided without any prices").
_OPTIONAL_PRICE_FILES = frozenset(("xocd_price.csv", "xocd_pricelists.csv"))
_RESERVED_KEYS = frozenset((
    "abstract break case catch class continue default do else final finally for foreach func goto if "
    "import instanceof native operator package private protected public return rule self static super "
    "switch throw transient try var while con prn aux nul com1 com2 com3 com4 com5 com6 com7 com8 com9 "
    "lpt1 lpt2 lpt3 lpt4 lpt5 lpt6 lpt7 lpt8 lpt9").split())


@dataclass
class XocdExportResult:
    """Outcome of an XOCD series export.

    When the series already exists and ``force`` was not set, nothing is written:
    ``needs_validation`` is True and ``diff`` holds the per-file row changes for
    the user to review before re-running with ``force=True``.
    """

    ok: bool = False
    folder: str = ""
    program: str = ""
    applied: bool = False
    needs_validation: bool = False
    files: dict[str, int] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    diff: dict[str, dict[str, list[list[str]]]] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
    findings: list[ExportFinding] = field(default_factory=list)
    error: str | None = None


class XocdExportService(BaseService):
    """Writes/merges a snapshot into an XOCD CSV package folder, per series."""

    # -- Program (series) key -------------------------------------------

    @staticmethod
    def _series_source(product) -> str:
        """The raw series name both keys derive from: the product's range (the
        commercial series, e.g. 'Aeron'), falling back to its code. Shared so the
        lower-case Program key and the upper-case Program_ID always name the same
        series - matching the OCD ``ocd_article.series`` field (e.g. 'AERON')."""
        return (getattr(product, "range_name", "") or getattr(product, "code", "") or "series")

    @staticmethod
    def program_key(product, snapshot=None) -> str:
        """Derive the XOCD ``Program`` serial key from a product: lower-case
        alphanumeric starting with a letter (``[a-z][a-z0-9]*``). With a snapshot it is built from
        the same label as the Product Workflow GroupCode (honouring its label override)."""
        override = str(getattr(snapshot, "generation_program_label", "") or "").strip()
        raw = override or XocdExportService._series_source(product)
        key = re.sub(r"[^a-z0-9]", "", raw.lower())
        if not key or not key[0].isalpha():
            key = "s" + key
        return key

    @staticmethod
    def series_id(product) -> str:
        """The sales product-line key (``Program_ID`` / OCD ``series``): the same
        series as :meth:`program_key`, upper-cased ``[A-Z0-9_]+`` (e.g. 'AERON').
        Legacy helper (Article OBX default); the XOCD export itself takes the Product Workflow
        GroupCode (:meth:`workflow_group_code`) and never derives one.
        """
        raw = XocdExportService._series_source(product)
        return re.sub(r"[^A-Z0-9_]", "", raw.upper()) or "SERIES"

    @staticmethod
    def program_from_group(group_code: str) -> str:
        """The ``Program`` serial key of a GroupCode: the same series, lower-case ``[a-z][a-z0-9]*``
        (``RATIODESKS`` -> ``ratiodesks``)."""
        key = re.sub(r"[^a-z0-9]", "", str(group_code or "").lower())
        return key if key[:1].isalpha() else "s" + key

    @staticmethod
    def export_program(snapshot) -> str:
        """The ``Program`` key :meth:`export_series` writes for this snapshot (GroupCode-derived), so
        other services (e.g. the price registry) key on exactly the same series."""
        if snapshot is None or getattr(snapshot, "product", None) is None:
            return ""
        group_code = XocdExportService.workflow_group_code(snapshot)
        return (XocdExportService.program_from_group(group_code) if group_code
                else XocdExportService.program_key(snapshot.product, snapshot))

    @staticmethod
    def workflow_group_code(snapshot) -> str:
        """The Product Workflow's GroupCode ("Product Line"), exactly as the Product panel shows and the
        MDB export writes it (``ProductIdentity.comgroup_code``). Never discovered from articles."""
        from services.product_mdb_export_service import ProductIdentity
        return ProductIdentity.from_snapshot(snapshot).comgroup_code

    # -- Public entry point ---------------------------------------------

    def export_series(
        self,
        snapshot: Snapshot,
        folder: str | Path,
        program: str | None = None,
        program_id: str | None = None,
        label: str | None = None,
        price_list: str = "STD",
        text_category: str = "1",
        force: bool = False,
        selected_article_ids: set[str] | None = None,
    ) -> XocdExportResult:
        """Export ``snapshot`` as one series into the XOCD package at ``folder``.

        A **new** series is written straight away. If the series **already
        exists** and ``force`` is False, nothing is written: the result carries
        ``needs_validation`` + a per-file ``diff`` for the user to review, then
        re-run with ``force=True`` to apply.

        ``selected_article_ids`` is the Workbench export scope (the Articles page Export
        column). When given, only the base articles, classes, properties, values and
        relation objects those articles reach through the Workbench's own scope rules
        (``build_class_creation_scope`` / ``classes_for_article_export``) are exported.
        ``None`` keeps the whole-series export.
        """
        result = XocdExportResult(folder=str(folder))
        if snapshot.product is None:
            result.error = "No product loaded."
            return result
        # Same rule as the MDB export: never guess an entity's RelObjID.
        conflict = relation_binding_error(snapshot)
        if conflict:
            result.error = conflict
            return result

        product = snapshot.product
        # The Product Workflow GroupCode is resolved ONCE from this snapshot; Program, Program_ID and
        # every article's SeriesID all come from it. Nothing else (catalogue items, product ranges,
        # other products, articles) can add or change a series.
        package_row = list((source_of(snapshot).get("package") or [[]])[0]) + [""] * 3
        source_program, _label, source_group = package_row[:3]
        program = program or str(source_program or "")
        group_code = str(source_group or "") or self.workflow_group_code(snapshot)
        program = program or (self.program_from_group(group_code) if group_code
                              else self.program_key(product, snapshot))
        if program_id is None:
            # Program_ID and every article's SeriesID are the Product Workflow GroupCode - one value
            # for the whole export, never derived from the articles; a missing one is an error.
            program_id = group_code
            if not program_id:
                result.error = ("The Product Workflow has no GroupCode (Product Line). Set the Product "
                                "range / label in the Product workflow before exporting XOCD.")
                return result
        # Label = the series designation (the range, e.g. 'Aeron'), NOT a single
        # product's name; matches the golden tCOMd_Package.reg_ProgramLabel.
        from services.product_mdb_export_service import ProductIdentity
        # The Product panel's Program Label (override, else the range) - same source as the GroupCode.
        label = label or (ProductIdentity.from_snapshot(snapshot).program_label or product.name or program)
        result.program = program

        out = Path(folder)

        ctx = {
            "program": program, "program_id": program_id, "label": label,
            "price_list": price_list, "text_category": text_category,
        }
        if selected_article_ids is not None:
            selected = {str(v) for v in selected_article_ids if str(v)}
            if not selected:
                result.error = "No articles selected: nothing is in the export scope."
                return result
            ctx["selected_article_ids"] = selected
        plan = self._plan(snapshot, out, ctx)
        if source_of(snapshot) and "value_texts" not in source_of(snapshot):
            result.logs.append(
                "This working copy holds no value-text links: open the MDB in Repository again "
                "so that value descriptions are exported.")
        unlinked = [str(row[0]) for row in source_of(snapshot).get("unlinked_relations") or []]
        if unlinked:
            result.logs.append(
                "Not exported, the MDB links these relations to no relation object (XOCD cannot "
                "hold them): " + ", ".join(unlinked[:10]) + (" ..." if len(unlinked) > 10 else "") + ".")
        if ctx.get("unbound_classes"):
            result.logs.append(
                "Not exported, no article uses these classes: " + ", ".join(ctx["unbound_classes"]))
        if ctx.get("dangling_relations"):
            names = ctx["dangling_relations"]
            result.logs.append(
                f"Not exported, {len(names)} relation(s) read a property no exported class has: "
                + ", ".join(names[:10]) + (" ..." if len(names) > 10 else "") + ".")
        result.findings = self.validate_plan(snapshot, ctx, plan)
        blocking = [f for f in result.findings if f.severity == ERROR]
        if blocking:
            result.error = "XOCD export not ready: " + "; ".join(
                f"{f.entity_id} [{f.field}]: {f.message}" for f in blocking)
            return result
        if ctx.get("binding_conflicts"):
            result.error = "Relation binding conflict: " + "; ".join(
                m for _, m in self._describe_binding_conflicts(
                    ctx["binding_conflicts"], ctx.get("value_binding_sources") or {}))
            return result

        # Existing series without force -> diff only, write nothing.
        if not force and self._program_exists(out, program):
            for path, key_index, key_value, rows in plan:
                if key_value != program:  # skip shared registry (price list / text category)
                    continue
                changes = self._diff(path, key_index, key_value, rows)
                if changes["added"] or changes["removed"]:
                    result.diff[path.name] = changes
            result.ok = True
            result.needs_validation = bool(result.diff)
            if result.needs_validation:
                result.logs.append(
                    f"Series '{program}' already exists; {len(result.diff)} file(s) "
                    "changed - review, then re-run with force=True."
                )
            else:
                result.logs.append(f"Series '{program}' already exists and is unchanged.")
            return result

        out.mkdir(parents=True, exist_ok=True)  # only once validation has passed
        # Every output is built in memory first, staged beside its target and swapped in together:
        # a failure at any point leaves the previous package exactly as it was.
        outputs: list[tuple[Path, bytes]] = []
        counts: dict[str, int] = {}
        try:
            for path, key_index, key_value, rows in plan:
                if path.name in _OPTIONAL_PRICE_FILES and not rows and not path.exists():
                    continue   # no applicable price data and nothing to clear: omit (spec: price tables optional)
                data, count = self._merged_bytes(path, key_index, key_value, rows)
                outputs.append((path, data))
                counts[path.name] = count
            table_outputs = self._value_table_outputs(snapshot, out, ctx)
            for path, data, count in table_outputs:
                outputs.append((path, data))
                counts[path.name] = count
            version = out / "xocd_version.csv"
            outputs.append((version, self._version_bytes(snapshot)))
            counts[version.name] = 1
        except (OSError, UnicodeError) as exc:
            result.error = f"XOCD package not written: {exc}"
            return result
        if not self._commit_outputs(outputs, result):
            return result
        result.files.update(counts)
        result.applied = True
        result.ok = True
        self._remove_stale_value_tables(out, program, {p.name for p, _d, _c in table_outputs}, result)
        result.logs.append(f"Exported series '{program}' into {out}")
        return result

    # -- Plan (build every file's rows without writing) -----------------

    def _plan(
        self, snapshot: Snapshot, out: Path, ctx: dict[str, Any]
    ) -> list[tuple[Path, int, str, list[list[Any]]]]:
        """Build every target file's rows as ``(path, key_index, key_value, rows)``
        without touching disk. ``key_value`` is the value the upsert replaces."""
        program = ctx["program"]
        ctx["_snapshot"] = snapshot
        classes = self.context.engineering_class_service.get_classes(snapshot)
        if ctx.get("selected_article_ids") is not None:
            classes = self._scope_classes(snapshot, ctx, classes)
            ctx["scoped_tables"] = self._scope_value_tables(snapshot, ctx, classes)
        else:
            # The per-property "Export MDB" tick applies to every export, not only to a selection.
            classes = export_enabled_classes(snapshot, classes)
        if source_of(snapshot):
            classes = self._article_bound_classes(snapshot, ctx, classes)
        ctx["text_available"] = self._available_texts(snapshot)
        ctx.setdefault("manufacturer_id", self._manufacturer_id(snapshot))
        # One identifier map feeds every dependent file (class, property, value, code scheme).
        ctx["class_ident"] = {c.name: c.name for c in classes}   # class names are never renamed
        entity_bindings: dict[str, Any] = {}
        relobj_rows, relation_rows, value_relobj, property_relobj = self._relations(
            snapshot, ctx, entity_bindings
        )
        ctx["binding_conflicts"] = list(entity_bindings.get("value_conflicts") or [])
        ctx["scoped_value_relobj"] = scoped_value_resolver(
            snapshot, self._group_token_by_base(snapshot, classes),
            {str(a): str(b) for a, b in self.base_code_entries(snapshot) if str(b or "").strip()},
            entity_bindings.get("unscoped_value") or {}, entity_bindings.get("scoped_value") or {},
            ctx["binding_conflicts"])
        scheme_rows, scheme_by_code = self._code_schemes(snapshot, ctx, classes)
        price_list_rows: list[list[Any]] = []
        price_rows: list[list[Any]] = []
        if getattr(snapshot, "price_records", None):
            lists = self._active_price_lists(snapshot, ctx)
            price_rows = self._prices(snapshot, ctx, lists)
            used = {row[1] for row in price_rows}
            price_list_rows = list({
                pl["id"]: [pl["id"], pl["label"]] for pl in lists if pl["id"] in used}.values())
        optional = self._mdb_source_tables(snapshot, ctx, classes)
        plan: list[tuple[Path, int, str, list[list[Any]]]] = [
            (out / "xocd_programs.csv", 0, program,
             [[program, ctx["program_id"], ctx["label"], ""]]),
            (out / "xocd_textcategories.csv", 0, ctx["text_category"],
             [[ctx["text_category"], "Default"]]),
            (out / "xocd_pricelists.csv", 0, frozenset(row[0] for row in price_list_rows), price_list_rows),
            (out / "xocd_price.csv", 0, program, price_rows),
            (out / "xocd_relationobj.csv", 0, program, relobj_rows),
            (out / "xocd_relation.csv", 0, program, relation_rows),
            (out / "xocd_article.csv", 0, program, self._articles(
                snapshot, ctx, scheme_by_code, entity_bindings.get("article"))),
            (out / "xocd_propertyclass.csv", 0, program, self._property_classes(
                snapshot, ctx, classes, entity_bindings.get("article_class"))),
            (out / "xocd_property.csv", 0, program,
             self._properties(snapshot, ctx, classes, property_relobj)),
            (out / "xocd_propertyvalue.csv", 0, program,
             self._property_values(snapshot, ctx, classes, value_relobj)),
            (out / "xocd_artbase.csv", 0, program, self._artbase(snapshot, ctx, classes)),
            (out / "xocd_codescheme.csv", 0, program, scheme_rows),
            (out / "xocd_packaging.csv", 0, program, self._packaging(snapshot, ctx)),
            # Held by an imported MDB only; written empty otherwise so the package is complete.
            *((out / name, 0, program, rows) for name, rows in optional.items()),
        ]
        if ctx.get("selected_article_ids") is not None:
            ctx["text_refs"] = self._text_references(plan)
        for filename, rows in self._text_files(snapshot, ctx).items():
            plan.append((out / filename, 0, program, rows))
        return plan

    def _article_bound_classes(self, snapshot: Snapshot, ctx: dict[str, Any], classes: list) -> list:
        """Only classes an exported article uses: XOCD declares a class through its article rows."""
        tokens = self._group_token_by_base(snapshot, classes)
        links = class_links_by_base(snapshot, self.base_code_entries(snapshot))
        bound = {
            str(cls.id)
            for code in self._base_codes(snapshot, ctx.get("selected_article_ids"))
            for cls in classes_for_base(snapshot, code, classes, tokens, links)
        }
        ctx["unbound_classes"] = [c.name for c in classes if str(c.id) not in bound]
        return [c for c in classes if str(c.id) in bound]

    def _mdb_source_tables(
        self, snapshot: Snapshot, ctx: dict[str, Any], classes: list
    ) -> dict[str, list[list[Any]]]:
        """Property groups, classification, tax and rounding rows of the source MDB
        (XOCD 4.3.2 sections 3.6, 3.11, 3.12 and 3.15)."""
        from services.price_update_service import PriceUpdateService

        program = ctx["program"]
        bases = self._base_codes(snapshot, ctx.get("selected_article_ids"))
        class_names = {c.name for c in classes} | {"*"}

        def cell(value: Any) -> Any:
            return "" if value is None else value

        def number(value: Any) -> Any:
            return int(value) if isinstance(value, float) and value.is_integer() else cell(value)

        def per_article(section: str) -> list[tuple[str, list[Any]]]:
            grouped = by_code(snapshot, section)
            return [(code, row) for code in bases for row in grouped.get(code, [])]

        source = source_of(snapshot)
        tables: dict[str, list[list[Any]]] = {
            "xocd_article2propgroup.csv": [
                [program, code, number(order), group, cell(text)]
                for code, (order, group, text) in per_article("article_property_groups")],
            "xocd_propertygroup.csv": [
                [program, cell(group), number(order), cell(class_name),
                 self._property_ident(snapshot, str(cell(prop)))]
                for group, order, class_name, prop in source.get("property_groups") or []
                if class_name in class_names],
            "xocd_rounding.csv": [
                [program, cell(name), *(number(v) for v in values)]
                for name, *values in source.get("roundings") or []],
            "xocd_articletaxes.csv": [
                [program, code, cell(tax), PriceUpdateService._bridge_ymd(start),
                 PriceUpdateService._bridge_ymd(end)]
                for code, (tax, start, end) in per_article("article_taxes")],
            "xocd_taxscheme.csv": [
                [program, cell(name), cell(country), cell(region), number(order), cell(kind), cell(category)]
                for name, country, region, order, kind, category in source.get("tax_schemes") or []],
            "xocd_classification.csv": [
                [program, code,
                 f"{system}-{version}" if version and "-" not in str(system) else cell(system),
                 cell(class_id)]
                for code, (system, version, class_id) in per_article("classification")],
        }
        return tables

    @staticmethod
    def _read_csv_rows(path: Path | None) -> list[list[str]]:
        """Rows of an existing XOCD CSV (empty when the file does not exist)."""
        if path is None or not path.is_file():
            return []
        with path.open("r", encoding=_ENCODING, newline="") as fh:
            return [row for row in csv.reader(fh, delimiter=_DELIM) if row]

    def _program_exists(self, out: Path, program: str) -> bool:
        """True when the series is already registered in ``xocd_programs.csv``."""
        path = out / "xocd_programs.csv"
        if not path.is_file():
            return False
        with path.open("r", encoding=_ENCODING, newline="") as fh:
            return any(row and row[0] == program for row in csv.reader(fh, delimiter=_DELIM))

    def _diff(
        self, path: Path, key_index: int, key_value: str, new_rows: list[list[Any]]
    ) -> dict[str, list[list[str]]]:
        """Row-level diff of this series' rows in ``path`` vs the freshly built
        ``new_rows``: ``{'added': [...], 'removed': [...]}`` (a change = one of each)."""
        existing: set[tuple[str, ...]] = set()
        if path.is_file():
            with path.open("r", encoding=_ENCODING, newline="") as fh:
                for row in csv.reader(fh, delimiter=_DELIM):
                    if row and len(row) > key_index and row[key_index] == key_value:
                        existing.add(tuple(row))
        new = {tuple(self._fmt(v) for v in r) for r in new_rows}
        return {
            "added": [list(r) for r in sorted(new - existing)],
            "removed": [list(r) for r in sorted(existing - new)],
        }

    # -- CSV read / merge / write ---------------------------------------

    def _merge(
        self, path: Path, key_index: int, key_value: str,
        new_rows: list[list[Any]], result: XocdExportResult,
    ) -> None:
        """Upsert: drop existing rows whose ``row[key_index] == key_value``, keep
        every other row (other series, ``*``/``$`` globals), append ``new_rows``."""
        try:
            kept: list[list[str]] = []
            if path.is_file():
                with path.open("r", encoding=_ENCODING, newline="") as fh:
                    for row in csv.reader(fh, delimiter=_DELIM):
                        if not row or (len(row) > key_index and row[key_index] == key_value):
                            continue
                        kept.append(row)
            formatted = [[self._fmt(v) for v in r] for r in new_rows]
            with path.open("w", encoding=_ENCODING, newline="") as fh:
                writer = csv.writer(fh, delimiter=_DELIM, lineterminator=_LINEEND)
                writer.writerows(kept)
                writer.writerows(formatted)
            result.files[path.name] = len(formatted)
        except OSError as exc:
            result.error = f"{path.name}: {exc}"

    def _merged_bytes(
        self, path: Path, key_index: int, key_value: str, new_rows: list[list[Any]],
    ) -> tuple[bytes, int]:
        """The upserted content of ``path`` (other series kept, this series replaced) and its new-row count.

        ``key_value`` may be a set of keys (shared registry files such as the price lists)."""
        keys = set(key_value) if isinstance(key_value, (set, frozenset)) else {key_value}
        kept: list[list[str]] = []
        if path.is_file():
            with path.open("r", encoding=_ENCODING, newline="") as fh:
                for row in csv.reader(fh, delimiter=_DELIM):
                    if not row or (len(row) > key_index and row[key_index] in keys):
                        continue
                    kept.append(row)
        formatted = [[self._fmt(v) for v in r] for r in new_rows]
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, delimiter=_DELIM, lineterminator=_LINEEND)
        writer.writerows(kept)
        writer.writerows(formatted)
        return buffer.getvalue().encode(_ENCODING), len(formatted)

    @staticmethod
    def _commit_outputs(outputs: list[tuple[Path, bytes]], result: XocdExportResult) -> bool:
        """Stage every file next to its target, then swap them in; roll back on any failure."""
        staged: list[tuple[Path, Path]] = []
        done: list[tuple[Path, bytes | None]] = []

        def discard() -> None:
            for _target, tmp in staged:
                try:
                    tmp.unlink()
                except OSError:
                    pass

        try:
            for path, data in outputs:
                tmp = path.with_name(path.name + ".xocd-tmp")
                tmp.write_bytes(data)
                staged.append((path, tmp))
            for path, tmp in staged:
                original = path.read_bytes() if path.is_file() else None
                os.replace(tmp, path)
                done.append((path, original))
        except OSError as exc:
            failed = (staged[len(done)][0].name if len(done) < len(staged)
                      else outputs[len(staged)][0].name if len(staged) < len(outputs) else "package")
            result.error = f"{failed}: {exc}. The previous XOCD package was left unchanged."
            for path, original in reversed(done):          # restore what was already swapped in
                try:
                    if original is None:
                        path.unlink()
                    else:
                        path.write_bytes(original)
                except OSError as restore_exc:
                    result.error += f" Could not restore {path.name}: {restore_exc}."
            discard()
            return False
        return True

    @staticmethod
    def _remove_stale_value_tables(out: Path, program: str, kept: set[str], result: XocdExportResult) -> None:
        """Delete this series' value-table CSVs (``<Program>_<name>_tbl.csv``) the export no longer produces.

        Programs are ``[a-z][a-z0-9]*`` (no underscore), so ``<Program>_`` belongs to exactly one series;
        other series' files, ``$`` global tables and every non-table file are never touched."""
        prefix = f"{program}_"
        try:
            candidates = [p for p in out.iterdir()
                          if p.is_file() and p.name.startswith(prefix) and p.name.endswith("_tbl.csv")]
        except OSError:
            return
        for path in sorted(candidates):
            if path.name in kept:
                continue
            try:
                path.unlink()
                result.removed.append(path.name)
                result.logs.append(f"Removed stale value table {path.name}")
            except OSError as exc:
                result.logs.append(f"Could not remove stale value table {path.name}: {exc}")

    @staticmethod
    def _fmt(value: Any) -> str:
        """Format a cell for OCD CSV: bool -> 1/0, None -> '', else str."""
        if value is None:
            return ""
        if isinstance(value, bool):
            return "1" if value else "0"
        return str(value)

    # -- Value-code helper ----------------------------------------------

    def _value_code_map(self, snapshot: Snapshot) -> dict[str, str]:
        """``{value_id: code}`` over property + option values, head-config codes
        resolved via :meth:`resolve_config_codes`."""
        resolved = self.context.engineering_class_service.resolve_config_codes(snapshot)
        flat: dict[str, str] = {}
        for pv in snapshot.property_values:
            code = ((pv.code or "").strip() or resolved.get(str(pv.property_id), {}).get(str(pv.id), ""))
            flat[str(pv.id)] = normalize_value_code(code)
        for ov in snapshot.option_values:
            flat[str(ov.id)] = normalize_value_code(ov.code)
        return flat

    @staticmethod
    def _prop_ident(name: str) -> str:
        """Canonical exported property identifier shared with Text-block keys."""
        return text_block_name(name)

    def _property_ident(self, snapshot: Snapshot, name: str) -> str:
        """The exported property identifier. An MDB working copy keeps native names
        (``Leg_Finish``): its relations and code schemes reference them verbatim."""
        if source_of(snapshot) and is_native_identifier(name):
            return str(name).strip()
        return self._prop_ident(name)

    @staticmethod
    def _ocd_date(value: Any, default: str) -> str:
        """OCD date as ``YYYYMMDD``. Accepts ISO ``YYYY-MM-DD`` (or any
        separatored form) and strips to digits; falls back to ``default`` when
        the source is empty or not a full date."""
        digits = re.sub(r"\D", "", str(value or ""))
        return digits[:8] if len(digits) >= 8 else default

    def _value_lengths(self, snapshot: Snapshot, ctx: dict[str, Any] | None = None) -> dict[str, int]:
        """``{property_id: max value-code length}`` - the ``Digits`` a Char
        property needs so pCon accepts its values (0 = reject everything)."""
        codes = self._value_code_map(snapshot)
        lengths: dict[str, int] = {}
        for pv in snapshot.property_values:
            if not self._value_in_scope(ctx, pv.property_id, pv.id):
                continue
            code = codes.get(str(pv.id), "")
            lengths[str(pv.property_id)] = max(lengths.get(str(pv.property_id), 0), len(code))
        for ov in snapshot.option_values:
            if not self._value_in_scope(ctx, ov.option_id, ov.id):
                continue
            code = codes.get(str(ov.id), "")
            lengths[str(ov.option_id)] = max(lengths.get(str(ov.option_id), 0), len(code))
        return lengths

    # -- Structural table builders --------------------------------------

    # Refresh-scoped memo (see ``EngineeringClassService.base_groups_memo``): resolving the identities
    # of a large load costs ~0.1 s and one Class Creation refresh asks for them once per group.
    # Only live between ``hold_identity_memo`` enter/exit, for one snapshot object.
    _identity_memo: dict | None = None
    _identity_memo_depth: int = 0
    _identity_memo_snapshot_id: int | None = None

    def hold_identity_memo(self, snapshot) -> None:
        if self._identity_memo_depth == 0:
            self._identity_memo = {}
            self._identity_memo_snapshot_id = id(snapshot)
        self._identity_memo_depth += 1

    def release_identity_memo(self) -> None:
        self._identity_memo_depth = max(0, self._identity_memo_depth - 1)
        if self._identity_memo_depth == 0:
            self._identity_memo = None
            self._identity_memo_snapshot_id = None

    def invalidate_identity_memo(self) -> None:
        if self._identity_memo is not None:
            self._identity_memo.clear()

    def resolve_base_identities(self, snapshot: Snapshot):
        """The canonical base-article identity map (see ``base_identity``): ``reduced_article``,
        then ``base_length_overrides``, then the price base. The single base rule shared by the
        Articles page, the Class workflow and the full-series and incremental exports."""
        memo = self._identity_memo
        if memo is not None and self._identity_memo_snapshot_id == id(snapshot):
            if "identities" not in memo:
                try:
                    memo["identities"] = self._resolve_base_identities(snapshot)
                except Exception as exc:  # replayed identically while the memo lives
                    memo["identities"] = exc
            cached = memo["identities"]
            if isinstance(cached, Exception):
                raise cached
            return cached
        return self._resolve_base_identities(snapshot)

    def _resolve_base_identities(self, snapshot: Snapshot):
        from services.engineering.base_identity import BaseIdentityConflict, resolve_base_identities

        identities = resolve_base_identities(snapshot, self._price_base_of(snapshot))
        if identities.id_conflicts:
            raise BaseIdentityConflict(identities.id_conflicts)
        return identities

    def _base_codes(self, snapshot: Snapshot, selected_article_ids: set[str] | None = None) -> list[str]:
        """Distinct base article codes in member order (optionally only the selected articles).

        Resolved by :func:`services.engineering.base_identity.resolve_base_identities`, so the
        article rows, class standardisation and the incremental export share one base rule.
        Prices are keyed by the price base (``PricingService._prefix_by_item``); where an explicit
        base differs from it the resolver records a divergence instead of silently re-keying.
        """
        return self.base_codes_from_entries(self.base_code_entries(snapshot), selected_article_ids)

    def base_code_entries(self, snapshot: Snapshot) -> list[tuple[str, str]]:
        """``(article_id, base)`` for every engineering member in member order.

        The selection-independent part of :meth:`_base_codes`: computing it once and filtering with
        :meth:`base_codes_from_entries` gives the same lists as calling ``_base_codes`` per selection,
        without rebuilding the price-base map for each one.
        """
        return self.resolve_base_identities(snapshot).entries

    @staticmethod
    def base_codes_from_entries(
        entries: list[tuple[str, str]], selected_article_ids: set[str] | None = None
    ) -> list[str]:
        """Distinct base codes of ``entries`` (optionally only the selected articles), first-seen order."""
        selected = {str(value) for value in selected_article_ids} if selected_article_ids is not None else None
        seen: set[str] = set()
        ordered: list[str] = []
        for article_id, base in entries:
            if selected is not None and article_id not in selected:
                continue
            if base and base not in seen:
                seen.add(base)
                ordered.append(base)
        return ordered

    def _price_base_of(self, snapshot: Snapshot) -> dict[str, str]:
        """Map each article code to its price base (article-set ``base_length``
        slice, PDM prefix length, ``.`` rule) - tier 3 of the canonical base rule (see
        ``base_identity``). ``PricingService._prefix_by_item`` overlays the canonical bases on
        it, so xocd_article and xocd_price share one base article key."""
        from services.pricing_service import PricingService
        return PricingService(self.context)._set_prefix_by_item(snapshot)


    @staticmethod
    def _positive_int(value: Any) -> int | None:
        try:
            number = int(float(str(value or "").strip()))
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    @staticmethod
    def _manufacturer_id(snapshot: Snapshot) -> str:
        """Sales manufacturer key: the Product panel's manufacturer, as the MDB export's ProductIdentity."""
        from services.product_mdb_export_service import ProductIdentity
        return ProductIdentity.from_snapshot(snapshot).manufacturer_code or _MANUFACTURER_ID

    def _available_texts(self, snapshot: Snapshot) -> set[tuple[str, str]] | None:
        """``{(text type, casefolded name)}`` of the blocks that will actually be written (non-empty
        text in some language), or None when the text service is unavailable (nothing is filtered)."""
        service = getattr(self.context, "engineering_text_service", None)
        if service is None:
            return None
        blocks = service.ensure_text_blocks(snapshot)
        languages = service.languages_for_blocks(blocks)
        return {
            (block.type_code, str(block.name).casefold())
            for block in blocks
            if block.type_code in _TEXT_FILES and any(block.get_language(lang) for lang in languages)
        }

    @staticmethod
    def _text_id(ctx: dict[str, Any], kinds: tuple[str, ...], name: str) -> str:
        """``name`` when a text block of one of ``kinds`` is exported under it, else ``""`` (no reference
        to a text that is never written - the MDB export links a TextID only to an existing text row)."""
        available = ctx.get("text_available")
        if available is None:
            return name
        return name if any((kind, str(name).casefold()) in available for kind in kinds) else ""

    def _articles(
        self, snapshot: Snapshot, ctx: dict[str, Any], scheme_by_code: dict[str, str],
        article_relobj: dict[str, int] | None = None,
    ) -> list[list[Any]]:
        """xocd_article rows (one per distinct base article), linked to their
        generated code scheme via ``SchemeID`` and, when bound, their relation
        object via ``RelObjID`` (0 = none)."""
        article_relobj = article_relobj or {}
        rows: list[list[Any]] = []
        series = by_code(snapshot, "article_series")
        for code in self._base_codes(snapshot, ctx.get("selected_article_ids")):
            rows.append([
                ctx["program"], "", code, "C", ctx.get("manufacturer_id") or _MANUFACTURER_ID,
                str(series[code][0][0]) if code in series else ctx["program_id"], self._text_id(ctx, ("artshort",), code),
                self._text_id(ctx, ("artlong",), code), article_relobj.get(code, 0), True, "C62",
                scheme_by_code.get(code, ""),
            ])
        return rows

    def _property_classes(
        self, snapshot: Snapshot, ctx: dict[str, Any], classes: list,
        articleclass_relobj: dict[tuple[str, str], int] | None = None,
    ) -> list[list[Any]]:
        """xocd_propertyclass rows: bind each base article only to the classes of
        its own group (the article set it belongs to), not every class. The
        ``RelObjID`` is the ArticleClass relation object (0 = none)."""
        articleclass_relobj = articleclass_relobj or {}
        token_by_base = self._group_token_by_base(snapshot, classes)
        class_links = class_links_by_base(snapshot, self.base_code_entries(snapshot))
        rows: list[list[Any]] = []
        for code in self._base_codes(snapshot, ctx.get("selected_article_ids")):
            position = 0
            for cls in classes_for_base(snapshot, code, classes, token_by_base, class_links):
                rows.append([
                    ctx["program"], code, 100 + position * 10, self._class_ident(ctx, cls.name), "",
                    articleclass_relobj.get((code, cls.name), 0),
                ])
                position += 1
        return rows

    @staticmethod
    def _text_references(plan) -> set[tuple[str, str]]:
        """``{(text type, casefolded TextID)}`` referenced by the rows about to be exported.

        A text block is exported iff an exported row points at it: article short/long text (ArticleID
        == code), property / option text (Property.TextID) and property / option value text
        (PropertyValue.TextID). Same blocks the MDB text export selects for the same articles, but
        derived from the exported rows so text and rows can never disagree."""
        rows = {path.name: data for path, _k, _v, data in plan}
        refs: set[tuple[str, str]] = set()
        for r in rows.get("xocd_article.csv", []):
            for kind in ("artshort", "artlong"):
                refs.add((kind, str(r[2]).casefold()))
        for r in rows.get("xocd_property.csv", []):
            for kind in ("property", "option"):
                refs.add((kind, str(r[4]).casefold()))
        for r in rows.get("xocd_propertyvalue.csv", []):
            for kind in ("propvalue", "optionvalue"):
                refs.add((kind, str(r[5]).casefold()))
        for r in rows.get("xocd_price.csv", []):
            refs.add(("price", str(r[7]).casefold()))
        return refs

    def _scope_value_tables(self, snapshot: Snapshot, ctx: dict[str, Any], classes: list) -> list:
        """Value combination tables restricted to the selection.

        Tables have no Workbench selection of their own; they are generated from the properties and
        the per-base (``COL_BAN``) article combinations. A column survives only if its property is
        exported; lines survive only for the selected base articles; a table whose parent column
        (dependency tables are named after it) is out of scope, or that is left without a line, is
        dropped. Source tables are never mutated."""
        import copy
        svc = self.context.engineering_value_table_service
        idents = {self._property_ident(snapshot, a.property_name).upper()
                  for c in classes for a in c.properties}
        bases = set(self._base_codes(snapshot, ctx["selected_article_ids"]))

        def prop_of(col: str) -> str:
            return col[4:] if col.startswith("COL_") else col

        scoped = []
        for table in svc.ensure_value_tables(snapshot):
            parent = f"COL_{table.name.upper()}"
            if parent in table.property_names and prop_of(parent) not in idents:
                continue
            cols = [c for c in table.property_names if c == "COL_BAN" or prop_of(c) in idents]
            data_cols = [c for c in cols if c != "COL_BAN"]
            if not data_cols:
                continue
            lines, seen = [], set()
            for line in table.lines:
                if "COL_BAN" in cols and "COL_BAN" in line and str(line["COL_BAN"]) not in bases:
                    continue
                kept = {c: line[c] for c in cols if c in line}
                if not any(c in kept for c in data_cols):
                    continue
                key = repr(sorted(kept.items(), key=lambda kv: kv[0]))
                if key not in seen:
                    seen.add(key)
                    lines.append(kept)
            if not lines:
                continue
            clone = copy.copy(table)
            clone.property_names = [c for c in cols if any(c in ln for ln in lines)]
            clone.access = {c: v for c, v in table.access.items() if c in clone.property_names}
            clone.lines = lines
            scoped.append(clone)
        return scoped

    @staticmethod
    def _value_in_scope(ctx: dict[str, Any] | None, source_id: Any, value_id: Any) -> bool:
        """True without a selection scope. With one, a value of an in-scope property/option must be
        carried by the selected articles; a missing mapping exports zero values, never all of them."""
        scope = (ctx or {}).get("scope")
        if scope is None:
            return True
        from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService
        allowed = PropertiesValuesMdbExportService._allowed_value_ids(scope, str(source_id))
        return allowed is None or str(value_id) in allowed

    def _scope_classes(self, snapshot: Snapshot, ctx: dict[str, Any], classes: list) -> list:
        """Class copies limited to what the selected articles reach, by the Workbench's own rules
        (``classes_for_article_export``, incl. the per-property export tick). Also sets ``ctx['scope']``."""
        import copy
        from services.class_creation_selection_service import build_class_creation_scope
        from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService

        selected = ctx["selected_article_ids"]
        entries = self.base_code_entries(snapshot)
        base_of = {str(a): str(b or "") for a, b in entries}
        found = {str(a) for a, b in entries if str(b or "").strip()}
        unknown = sorted(selected - found)
        if unknown:
            ctx["scope_errors"] = [(u, "Article.ArticleID", "selected article has no generated base article")
                                   for u in unknown]
        ctx["scope"] = build_class_creation_scope(snapshot, selected, base_of=base_of)
        union = PropertiesValuesMdbExportService._assignment_union(snapshot, classes, selected, base_of=base_of)
        scoped = []
        for cls in classes:
            wanted = union.get(str(cls.name or "").strip())
            if not wanted:
                continue
            clone = copy.copy(cls)
            clone.properties = [wanted[a.property_id] for a in cls.properties if a.property_id in wanted]
            scoped.append(clone)
        return scoped

    def _scope_relations(self, relations: list, ctx: dict[str, Any]) -> list:
        """Relation objects relevant to the selection, by the same predicate as the MDB relation
        export: bound to a selected base / its classes / in-scope property or value, or unbound
        (product level). An object shared beyond the selection is reported, not half-exported."""
        scope = ctx["scope"]
        base_codes = set(self._base_codes(ctx["_snapshot"], ctx["selected_article_ids"]))
        class_names = set(ctx.get("class_ident") or {})
        prop_ids = set(scope.property_ids) | set(scope.option_ids)
        value_ids = {str(v) for vs in list(scope.property_value_ids.values())
                     + list(scope.option_value_ids.values()) for v in vs}
        kept = []
        for rel in relations:
            articles = {str(v) for v in (getattr(rel, "article_codes", []) or [])}
            classes = {(str(a), str(c)) for a, c in (getattr(rel, "article_classes", []) or [])}
            props = {str(v) for v in (getattr(rel, "property_ids", []) or []) if str(v)}
            if getattr(rel, "property_id", ""):
                props.add(str(rel.property_id))
            vals = {str(v) for v in (getattr(rel, "value_ids", []) or []) if str(v)}
            if getattr(rel, "value_id", ""):
                vals.add(str(rel.value_id))
            scoped_vals = {(str(b), str(v)) for b, v in (getattr(rel, "base_value_ids", []) or []) if str(v)}
            bound = bool(articles or classes or props or vals or scoped_vals)
            relevant = (
                any(b in base_codes and v in value_ids for b, v in scoped_vals)
                or bool(articles & base_codes)
                or any(a in base_codes and c in class_names for a, c in classes)
                or bool(props & prop_ids) or bool(vals & value_ids))
            if relevant and bound and (
                    articles - base_codes
                    or {(a, c) for a, c in classes if a not in base_codes or c not in class_names}
                    or props - prop_ids or vals - value_ids):
                ctx.setdefault("scope_errors", []).append((
                    str(getattr(rel, "name", "")), "RelationObj.Bindings",
                    "relation object is shared beyond the selected articles; select every article "
                    "that uses its bindings"))
            if relevant or not bound:
                kept.append(rel)
        # Value-table constraints follow their (scoped) table: rewritten to the scoped table, or
        # dropped with it.
        import copy
        tables = {f"C_{t.name.upper()}": t for t in ctx.get("scoped_tables") or []}
        all_tables = {f"C_{t.name.upper()}" for t in
                      self.context.engineering_value_table_service.ensure_value_tables(ctx["_snapshot"])}
        svc = self.context.engineering_value_table_service
        result = []
        for rel in kept:
            name = getattr(rel, "name", "")
            if name in tables:
                rel = copy.copy(rel)
                rel.body = svc.constraint_body(tables[name])
            elif name in all_tables:
                continue
            result.append(rel)
        return result

    @staticmethod
    def _class_ident(ctx: dict[str, Any], name: str) -> str:
        """The class name as exported: identical to the Workbench name (invalid names are rejected, never renamed)."""
        return name

    def validate_plan(
        self, snapshot: Snapshot, ctx: dict[str, Any],
        plan: list[tuple[Path, int, str, list[list[Any]]]],
    ) -> list[ExportFinding]:
        """Export-readiness findings for a built plan; every one names the original entity and
        the offending field. Nothing is repaired or suppressed here."""
        findings: list[ExportFinding] = []
        for entity, field_, message in ctx.get("scope_errors") or []:
            findings.append(ExportFinding("scope", entity, field_, ERROR, message))

        def err(kind: str, entity: str, field_: str, message: str) -> None:
            findings.append(ExportFinding(kind, entity, field_, ERROR, message))

        for entity, message in ctx.get("relation_conflicts") or []:
            err("relation", entity, "Relation.RelationName", message)

        rows = {path.name: data for path, _k, _v, data in plan}
        # Class names: the incremental MDB export's policy (check_class_names) - OFML identifier, at most 50
        # characters, unique case-insensitively. Invalid names are rejected, never renamed.
        names = list((ctx.get("class_ident") or {}).keys())
        verdict = check_class_names(names)
        for message in verdict.blocking:
            err("property_class", message.split("'")[1] if "'" in message else "class", "PropertyClass.Name", message)
        for message in verdict.warnings:
            findings.append(ExportFinding("property_class", message.split("'")[1], "PropertyClass.Name",
                                          WARNING, message))

        # Series key: Program_ID (xocd_programs) and every article's SeriesID are one value.
        series = str(ctx.get("program_id") or "")
        if len(series) > _SERIES_ID_MAX or not _SERIES_ID_OK.fullmatch(series):
            err("program", ctx.get("program", ""), "Program_ID/SeriesID",
                f"Product Workflow GroupCode '{series}' must be [A-Z0-9_]+ and at most {_SERIES_ID_MAX} "
                "characters (XOCD Program_ID / SeriesID); correct it in the Product workflow")
        for label, key in (("Program", str(ctx.get("program") or "")), ("Program_ID/SeriesID", series)):
            if key.casefold() in _RESERVED_KEYS:
                err("program", key, label, f"'{key}' is a reserved keyword (XOCD 4.3.2 section 2.1)")
        manufacturer = str(ctx.get("manufacturer_id") or "")
        if len(manufacturer) > _MANUFACTURER_ID_MAX:
            err("article", manufacturer, "Article.ManufacturerID",
                f"longer than {_MANUFACTURER_ID_MAX} characters")
        for row in rows.get("xocd_article.csv", []):
            if str(row[5]) != series:
                err("article", str(row[2]), "Article.SeriesID",
                    f"'{row[5]}' differs from the series Program_ID '{series}'")
            if len(str(row[2])) > 80:
                err("article", str(row[2]), "Article.ArticleID", "longer than 80 characters")

        # Cross-table references must resolve to an exported class / property.
        classes = {r[3] for r in rows.get("xocd_propertyclass.csv", [])}
        props = {(r[1], r[2]) for r in rows.get("xocd_property.csv", [])}
        for r in rows.get("xocd_property.csv", []):
            if r[1] not in classes:
                err("property", f"{r[1]}.{r[2]}", "Property.PropertyClass",
                    "no xocd_propertyclass row with this class")
        for r in rows.get("xocd_propertyvalue.csv", []):
            if r[2] not in classes:
                err("property_value", f"{r[2]}.{r[3]}={r[10]}", "PropertyValue.PropertyClass",
                    "no xocd_propertyclass row with this class")
            elif (r[2], r[3]) not in props:
                err("property_value", f"{r[2]}.{r[3]}={r[10]}", "PropertyValue.Property",
                    "property does not exist in this class")

        # Relation references: every RelObjID used must be a defined relation object (> 0), every
        # relation object must have its knowledge under RelName, and RelationName/BlockNr is a key.
        relobj_ids = {r[1] for r in rows.get("xocd_relationobj.csv", [])}
        for file_name, column, entity in (
            ("xocd_article.csv", 8, "Article"), ("xocd_propertyclass.csv", 5, "PropertyClass"),
            ("xocd_property.csv", 5, "Property"), ("xocd_propertyvalue.csv", 6, "PropertyValue"),
        ):
            for r in rows.get(file_name, []):
                rel_id = r[column]
                if rel_id not in (0, "", None) and rel_id not in relobj_ids:
                    err("relation", f"{entity} {r[2] if file_name == 'xocd_article.csv' else r[1:4]}",
                        f"{entity}.RelObjID", f"RelObjID {rel_id} has no xocd_relationobj row")
        relation_keys = [(r[0], r[1], r[2]) for r in rows.get("xocd_relation.csv", [])]
        for key in {k for k in relation_keys if relation_keys.count(k) > 1}:
            err("relation", str(key[1]), "Relation.RelationName/BlockNr", "duplicate key in xocd_relation")
        defined = {r[1] for r in rows.get("xocd_relation.csv", [])}
        for r in rows.get("xocd_relationobj.csv", []):
            if r[3] not in defined:
                err("relation", str(r[3]), "RelationObj.RelName",
                    f"RelObjID {r[1]} names relation '{r[3]}' that has no xocd_relation rows")
            if not isinstance(r[1], int) or r[1] <= 0:
                err("relation", str(r[3]), "RelationObj.RelObjID", f"RelObjID {r[1]} must be > 0")

        # Prices: every price list used is defined (labels unique), every priced article is exported,
        # article-independent prices carry a variant condition, and prices follow the current base articles.
        price_rows = rows.get("xocd_price.csv", [])
        lists = {r[0]: r[1] for r in rows.get("xocd_pricelists.csv", [])}
        labels = list(lists.values())
        for label in {v for v in labels if labels.count(v) > 1}:
            err("price", str(label), "PriceLists.Label", "price list labels must be unique")
        # Price lists are shared across series (the file is keyed by list id, not by Program): this export
        # may update a list row only when no OTHER series prices with it, and a label never repeats.
        lists_path = next((path for path, *_ in plan if path.name == "xocd_pricelists.csv"), None)
        prices_path = next((path for path, *_ in plan if path.name == "xocd_price.csv"), None)
        if lists_path is not None and lists:
            existing = {r[0]: r[1] for r in self._read_csv_rows(lists_path) if len(r) > 1}
            used_by_others = {r[1] for r in self._read_csv_rows(prices_path)
                              if prices_path is not None and len(r) > 1 and r[0] != ctx.get("program")}
            for list_id, label in lists.items():
                if existing.get(list_id, label) != label and list_id in used_by_others:
                    err("price", str(list_id), "PriceLists.Label",
                        f"price list '{list_id}' is already defined as '{existing[list_id]}' and priced by "
                        "another series; exporting it as '" + str(label) + "' would relabel that series' list")
                for other_id, other_label in existing.items():
                    if other_id != list_id and str(other_label).casefold() == str(label).casefold():
                        err("price", str(list_id), "PriceLists.Label",
                            f"label '{label}' is already used by price list '{other_id}' (labels must be unique)")
        exported_articles = {r[2] for r in rows.get("xocd_article.csv", [])}
        for r in price_rows:
            if r[1] not in lists:
                err("price", str(r[2]), "Price.PriceList", f"price list '{r[1]}' has no xocd_pricelists row")
            if r[2] != "*" and r[2] not in exported_articles:
                err("price", str(r[2]), "Price.ArticleID", "priced article is not an exported base article")
            if r[2] == "*" and not str(r[3]):
                err("price", "*", "Price.Variantcondition",
                    "an article-independent price needs a variant condition (XOCD 4.3.2 section 3.10)")
            if r[7] and ("price", str(r[7]).casefold()) not in (ctx.get("text_available") or set()):
                err("price", str(r[2]), "Price.TextID", f"price text '{r[7]}' is not exported")
        if price_rows and ctx.get("_snapshot") is not None:
            from services.engineering.base_identity import describe_price_base_conflicts, stale_price_bases
            stale = stale_price_bases(ctx["_snapshot"], self.resolve_base_identities(ctx["_snapshot"]))
            if stale:
                err("price", "price records", "Price.ArticleID", describe_price_base_conflicts(stale))
        return findings

    def _group_token_by_base(self, snapshot: Snapshot, classes: list) -> dict[str, str]:
        """base article code -> the class-name token of its group. Each article
        set is matched to the group whose class properties overlap it most; the
        set's base articles inherit that group's token, so a base binds only to
        its group's ``<Token>_*`` classes."""
        token_ents: dict[str, set] = {}
        for cls in classes:
            token = cls.name.rsplit("_", 1)[0]
            token_ents.setdefault(token, set()).update(a.property_id for a in cls.properties)
        identities = self.resolve_base_identities(snapshot)
        code_by_id = {str(a.id): a.code for a in snapshot.articles if a.code}
        out: dict[str, str] = {}
        # Base-article classes (``<BASE>_ATTRIBUTE/_OPTION/_VISUAL``) bind by exact base code: two
        # bases with identical properties must never be matched by property overlap.
        for base in self._base_codes(snapshot):
            if base in token_ents:
                out[base] = base
        for aset in getattr(snapshot, "article_sets", None) or []:
            set_ents = {str(a.id) for a in aset.properties} | {str(a.id) for a in aset.options}
            # Best fit = most overlap, then the SMALLEST group (most specific) so a
            # subset set (e.g. AER7) doesn't get pulled into a larger group (AER).
            best, best_key = None, (0, 0)
            for token, ents in token_ents.items():
                overlap = len(ents & set_ents)
                if overlap == 0:
                    continue
                key = (overlap, -len(ents))
                if key > best_key:
                    best, best_key = token, key
            if best is None:
                continue
            for aid in aset.article_ids:
                code = code_by_id.get(str(aid), "")
                base = identities.base_of(aid) or code
                if base and base not in out:
                    out[base] = best
        return out

    def _properties(
        self, snapshot: Snapshot, ctx: dict[str, Any], classes: list,
        property_relobj: dict[str, int] | None = None,
    ) -> list[list[Any]]:
        """xocd_property rows. PropertyName is the normalized identifier (no
        spaces) so relations and the code scheme can reference it."""
        digits = self._value_lengths(snapshot, ctx)
        property_relobj = property_relobj or {}
        rows: list[list[Any]] = []
        for cls in classes:
            for position, a in enumerate(cls.properties):
                prop_key = self._property_ident(snapshot, a.property_name)
                scope = "RG" if (a.usage or "").lower().startswith("g") else "C"
                width = required_digits(declared=digits.get(a.property_id, 0), width=getattr(a, "width", 0))
                rows.append([
                    ctx["program"], self._class_ident(ctx, cls.name), prop_key, 100 + position * 10,
                    self._text_id(ctx, ("property", "option"), a.text_block or prop_key),
                    property_relobj.get(str(a.property_id), 0),
                    (a.type or "C")[:1] or "C",
                    width, 0, False, False, False, False, scope, 0, "",
                ])
        return rows

    def _property_values(
        self, snapshot: Snapshot, ctx: dict[str, Any], classes: list,
        value_relobj: dict[str, int],
    ) -> list[list[Any]]:
        """xocd_propertyvalue rows (per class property value, keyed by code).
        A value precondition sets ``RelObjID`` to its relation object."""
        pv_by: dict[str, list] = {}
        for pv in snapshot.property_values:
            if self._value_in_scope(ctx, pv.property_id, pv.id):
                pv_by.setdefault(str(pv.property_id), []).append(pv)
        ov_by: dict[str, list] = {}
        for ov in snapshot.option_values:
            if self._value_in_scope(ctx, ov.option_id, ov.id):
                ov_by.setdefault(str(ov.option_id), []).append(ov)
        codes = self._value_code_map(snapshot)
        imported_texts = {
            (str(c).casefold(), str(p).casefold(), str(code)): str(name)
            for c, p, code, name in source_of(snapshot).get("value_texts") or []}

        rows: list[list[Any]] = []
        for cls in classes:
            for a in cls.properties:
                # Text (T) properties take free-text input, not enumerated values;
                # pCon rejects values on them, so never emit value rows for them.
                if (a.type or "").strip().upper().startswith("T"):
                    continue
                prop_key = self._property_ident(snapshot, a.property_name)
                values = pv_by.get(a.property_id) or ov_by.get(a.property_id) or []
                # PDM lists a value once per product sub-series, so the union
                # carries the same value under several ids. Collapse them exactly
                # as Class Creation does (keep the coded twin, distinct codes).
                values = collapse_duplicate_values(values, lambda v: codes.get(str(v.id), ""))
                pos = 0
                # OCD requires a unique code per property. After collapsing true
                # duplicates, distinct values that still decode to the same code
                # (a lumped property golden models as several) would collide, so
                # keep the first per code.
                seen_codes: set[str] = set()
                for value in values:
                    code = codes.get(str(value.id), "")
                    if not code or code in seen_codes:
                        continue
                    seen_codes.add(code)
                    rows.append([
                        ctx["program"], "", self._class_ident(ctx, cls.name), prop_key, 100 + pos * 10,
                        next(filter(None, (
                            self._text_id(ctx, ("propvalue", "optionvalue"), name)
                            for name in [imported_texts.get((cls.name.casefold(), prop_key.casefold(), code), ""),
                                         f"{prop_key}_{code}", f"{self._prop_ident(a.property_name)}_{code}",
                                         *value_text_names(a, str(value.id), code)])), ""),
                        (ctx["scoped_value_relobj"](cls, str(value.id)) if ctx.get("scoped_value_relobj")
                         else value_relobj.get(str(value.id))) or 0,
                        False, False, "EQ", code, "", "", "", "", "",
                    ])
                    pos += 1
        return rows

    @staticmethod
    def _entry_signature(entries: list) -> tuple:
        """The incremental MDB export's identity of a Relation Object's logic: its ordered-insensitive set of
        (body, type, domain, order) entries."""
        return tuple(sorted(
            (str(getattr(r, "body", "") or ""), str(getattr(r, "type_code", "1")),
             str(getattr(r, "domain", "C")), int(getattr(r, "order", 100) or 0))
            for r in entries))

    def _club_shared_value_bindings(self, relation_objects: list) -> tuple[list, list[str]]:
        """Resolve values bound to several Relation Objects exactly as the incremental MDB relation export does.

        * identical entry sets -> the first object keeps the binding, the others drop that value;
        * different entry sets  -> one ``B_CLUBBED`` object owns every entry of the members and takes the value.

        Returns ``(relation_objects, notes)``; the input list is returned untouched when nothing is shared."""
        entries_by_key: dict[str, list] = {}
        name_by_key: dict[str, str] = {}
        for rel in relation_objects:
            key = relation_object_key(rel)
            entries_by_key.setdefault(key, []).append(rel)
            name_by_key.setdefault(key, str(getattr(rel, "name", "") or ""))
        slots: dict[tuple, list[str]] = {}
        for rel in relation_objects:
            key = relation_object_key(rel)
            ids = [str(v) for v in (getattr(rel, "value_ids", []) or []) if str(v)]
            single = str(getattr(rel, "value_id", "") or "")
            if single and single not in ids:
                ids.insert(0, single)
            claims = [("value", vid) for vid in ids] + [
                ("scoped", str(b), str(v)) for b, v in (getattr(rel, "base_value_ids", []) or []) if str(v)]
            for slot in claims:
                members = slots.setdefault(slot, [])
                if key not in members:
                    members.append(key)
        shared = {slot: members for slot, members in slots.items() if len(members) > 1}
        if not shared:
            return relation_objects, []

        notes: list[str] = []
        signature = {k: self._entry_signature(v) for k, v in entries_by_key.items()}
        drop: dict[str, set[tuple]] = {}            # object key -> slots it gives up
        clubs: dict[tuple[str, ...], dict[str, Any]] = {}
        for slot, members in shared.items():
            if len({signature[m] for m in members}) == 1:
                for later in members[1:]:
                    drop.setdefault(later, set()).add(slot)
                notes.append(
                    f"Relation Objects {', '.join(repr(name_by_key[m]) for m in members)} carry identical entries "
                    f"and share {slot[-1]}; the first binding is kept.")
                continue
            club = clubs.setdefault(tuple(sorted(members)), {"members": list(members), "slots": []})
            club["slots"].append(slot)
            for member in members:
                drop.setdefault(member, set()).add(slot)

        taken = {str(getattr(r, "name", "") or "").casefold() for r in relation_objects}
        result: list = []
        for rel in relation_objects:
            gone = drop.get(relation_object_key(rel))
            if not gone:
                result.append(rel)
                continue
            clone = copy.copy(rel)
            clone.value_ids = [v for v in (rel.value_ids or []) if ("value", str(v)) not in gone]
            clone.value_id = "" if ("value", str(rel.value_id or "")) in gone else rel.value_id
            clone.base_value_ids = [(b, v) for b, v in (rel.base_value_ids or [])
                                    if ("scoped", str(b), str(v)) not in gone]
            result.append(clone)
        for number, club in enumerate(clubs.values(), start=1):
            name = suggest_object_name("B", "CLUBBED", taken)
            taken.add(name.casefold())
            ordered: list = []
            seen_entries: set[tuple[str, str]] = set()
            for member in club["members"]:
                for rel in sorted(entries_by_key[member],
                                  key=lambda r: (int(getattr(r, "order", 100) or 0), entry_name_of(r).casefold())):
                    ident = (entry_name_of(rel).casefold(), str(getattr(rel, "body", "") or ""))
                    if ident not in seen_entries:
                        seen_entries.add(ident)
                        ordered.append(rel)
            values = list(dict.fromkeys(slot[1] for slot in club["slots"] if slot[0] == "value"))
            scoped = [(slot[1], slot[2]) for slot in club["slots"] if slot[0] == "scoped"]
            for position, rel in enumerate(ordered):
                entry = copy.copy(rel)
                entry.name = name
                entry.relation_name = entry_name_of(rel)       # never re-derived from the new object name
                entry.rel_obj_id, entry.relation_id = f"club:{number}", ""
                entry.order = 100 + 10 * position
                entry.value_ids = list(values) if position == 0 else list(values)
                entry.value_id = ""
                entry.base_value_ids = list(scoped)
                entry.property_id, entry.property_ids = "", []
                entry.article_codes, entry.article_classes = [], []
                result.append(entry)
            notes.append(
                f"Relation Objects {', '.join(repr(name_by_key[m]) for m in club['members'])} bind the same "
                f"value(s) {', '.join(str(s[-1]) for s in club['slots'])}; combined into Relation Object "
                f"'{name}' owning all their entries.")
        return result, notes

    @staticmethod
    def _value_binding_sources(relation_objects: list) -> dict[str, list[str]]:
        """``{value id: ["'<object>' (entry '<entry>', rel_obj_id <id>)", ...]}`` for diagnostics."""
        sources: dict[str, list[str]] = {}
        for rel in relation_objects:
            ids = [str(v) for v in (getattr(rel, "value_ids", []) or []) if str(v)]
            single = str(getattr(rel, "value_id", "") or "")
            if single and single not in ids:
                ids.append(single)
            ids += [str(v) for _b, v in (getattr(rel, "base_value_ids", []) or []) if str(v)]
            label = (f"'{getattr(rel, 'name', '')}' (entry '{entry_name_of(rel)}', "
                     f"rel_obj_id {getattr(rel, 'rel_obj_id', '') or 'none'})")
            for vid in ids:
                if label not in sources.setdefault(vid, []):
                    sources[vid].append(label)
        return sources

    @staticmethod
    def _describe_binding_conflicts(conflicts: list, sources: dict[str, list[str]]) -> list:
        """The same conflicts with the Relation Objects (and source records) that bind the value named."""
        described = []
        for slot, message in conflicts:
            value_id = str(slot[-1]) if isinstance(slot, tuple) and slot else ""
            bound = sources.get(value_id)
            described.append((slot, f"{message}: {'; '.join(bound)}" if bound else message))
        return described

    def _relations(
        self, snapshot: Snapshot, ctx: dict[str, Any],
        entity_bindings: dict[str, Any] | None = None,
    ) -> tuple[list[list[Any]], list[list[Any]], dict[str, int], dict[str, int]]:
        """xocd_relationobj + xocd_relation rows and entity-to-RelObjID maps.

        XOCD links a relation object to its knowledge by NAME (``RelName`` ==
        ``RelationName``); the body is split into ``BlockNr`` lines of <= 255
        characters. ``RelObjID`` is the only numeric key in the XOCD data.
        When ``entity_bindings`` is given it is filled with the Article /
        ArticleClass RelObjID maps and conflicts, resolved exactly as the MDB
        export resolves them.
        """
        # Same source set as the incremental MDB relation export: ``ensure_relation_objects`` keeps
        # imported, authored AND edited generated relations and only appends newly derivable ones.
        relation_service = self.context.engineering_relation_service
        ensure = getattr(relation_service, "ensure_relation_objects", None)
        relation_objects = ensure(snapshot) if ensure else relation_service.build_relation_objects(snapshot)
        if source_of(snapshot):
            relation_objects = self._drop_dangling_preconditions(snapshot, relation_objects, ctx)
        if ctx.get("scope") is not None:
            relation_objects = self._scope_relations(relation_objects, ctx)
        # One PropValue holds ONE RelObjID. Like the incremental MDB export: objects with identical entries are
        # one logical relation (first kept); different objects binding the same value are combined into one
        # ``B_CLUBBED`` object that owns all their entries. Source objects are never modified (copies).
        ctx["value_binding_sources"] = self._value_binding_sources(relation_objects)
        relation_objects, club_notes = self._club_shared_value_bindings(relation_objects)
        ctx["relation_notes"] = club_notes
        obj_rows: list[list[Any]] = []
        rel_rows: list[list[Any]] = []
        value_relobj: dict[str, int] = {}
        property_relobj: dict[str, int] = {}
        # Rows of one imported relation object (shared rel_obj_id) are one
        # container: they share a RelObjID, so an Article/ArticleClass bound to
        # the container references every relation in it (as the MDB export does).
        ids_by_key: dict[str, int] = {}
        # RelObjID is stable across exports: an imported object keeps its numeric ``rel_obj_id`` (as the
        # MDB export does); generated objects take the lowest free number, never one an import reserves.
        reserved_ids = {n for n in (self._positive_int(getattr(r, "rel_obj_id", "")) for r in relation_objects)
                        if n is not None}
        used_ids: set[int] = set()

        def object_id(rel_key: str, rel_obj) -> int:
            preferred = self._positive_int(getattr(rel_obj, "rel_obj_id", ""))
            if preferred is not None and preferred not in used_ids:
                chosen = preferred
            else:
                chosen = 1
                while chosen in used_ids or chosen in reserved_ids:
                    chosen += 1
            used_ids.add(chosen)
            ids_by_key[rel_key] = chosen
            return chosen

        # XOCD identifies a relation's knowledge by (Program, RelationName, BlockNr), so one entry
        # name can hold exactly one body. The same relation shared by several objects/entries is
        # written once; the same name with a different body cannot be represented and is reported
        # (``ctx['relation_conflicts']``), never merged or silently dropped.
        written: dict[str, tuple[str, str]] = {}   # casefolded entry name -> (name, normalized body)
        seen_obj_rows: set[tuple] = set()
        conflicts: list[tuple[str, str]] = []
        ctx["relation_conflicts"] = conflicts
        for rel in relation_objects:
            key = relation_object_key(rel)
            rel_id = ids_by_key.get(key) or object_id(key, rel)
            rel_name = entry_name_of(rel)
            body_text = "\n".join((rel.body or "").splitlines())
            prior = written.get(rel_name.casefold())
            shared = prior is not None
            if prior is None:
                written[rel_name.casefold()] = (rel_name, body_text)
            elif prior[0] != rel_name:
                conflicts.append((rel_name, (
                    f"Relation entry names '{prior[0]}' and '{rel_name}' (Relation Object '{rel.name}') "
                    "differ only by case; XOCD identifies a relation by name.")))
            elif prior[1] != body_text:
                conflicts.append((rel_name, (
                    f"Relation entry name '{rel_name}' (Relation Object '{rel.name}') is used by "
                    "relations with different bodies; XOCD holds one body per RelationName.")))
            obj_row = [ctx["program"], rel_id, rel.order, rel_name, rel.type_code, rel.domain]
            if tuple(obj_row) not in seen_obj_rows:
                seen_obj_rows.add(tuple(obj_row))
                obj_rows.append(obj_row)
            block_nr = 1
            for line in [] if shared else (rel.body or "").splitlines() or [""]:
                chunk = line
                while len(chunk) > _CODE_BLOCK_MAX:
                    rel_rows.append([ctx["program"], rel_name, block_nr, chunk[:_CODE_BLOCK_MAX]])
                    block_nr += 1
                    chunk = chunk[_CODE_BLOCK_MAX:]
                rel_rows.append([ctx["program"], rel_name, block_nr, chunk])
                block_nr += 1
            value_ids = list(getattr(rel, "value_ids", []) or [])
            value_id = str(getattr(rel, "value_id", "") or "")
            if value_id and value_id not in value_ids:
                value_ids.insert(0, value_id)
            for bound_value_id in value_ids:
                if bound_value_id:
                    value_relobj[str(bound_value_id)] = rel_id
            # Deliberately do not populate property_relobj. Relation Objects
            # are linked to PropValue rows only; Property rows remain unlinked.
        if entity_bindings is not None:
            articles, article_classes, conflicts = resolve_entity_bindings(relation_objects)
            entity_bindings["article"] = {
                code: ids_by_key[key] for code, key in articles.items() if key in ids_by_key
            }
            entity_bindings["article_class"] = {
                pair: ids_by_key[key] for pair, key in article_classes.items() if key in ids_by_key
            }
            entity_bindings["conflicts"] = conflicts
            scoped_map: dict = {}
            unscoped_map: dict = {}
            value_conflicts: list = []
            collect_value_bindings(
                relation_objects, lambda r: ids_by_key.get(relation_object_key(r)),
                unscoped_map, scoped_map, value_conflicts)
            entity_bindings["scoped_value"] = scoped_map
            entity_bindings["unscoped_value"] = unscoped_map
            entity_bindings["value_conflicts"] = value_conflicts
        return obj_rows, rel_rows, value_relobj, property_relobj

    @staticmethod
    def _drop_dangling_preconditions(snapshot: Snapshot, relations: list, ctx: dict[str, Any]) -> list:
        """MDB working copy: leave out derived preconditions on properties no class exports.

        Imported and hand-authored relations are never touched.
        """
        known = {property_squash(a.property_name)
                 for c in snapshot.engineering.classes for a in c.properties}
        if not known:
            return relations
        kept, dropped = [], []
        for rel in relations:
            own = rel.rel_obj_id or rel.relation_id or getattr(rel, "authored", False)
            if not own and reads_unknown_property(rel.body, known):
                dropped.append(entry_name_of(rel))
            else:
                kept.append(rel)
        if dropped:
            ctx["dangling_relations"] = dropped
        return kept

    def _code_schemes(
        self, snapshot: Snapshot, ctx: dict[str, Any], classes: list
    ) -> tuple[list[list[Any]], dict[str, str]]:
        """xocd_codescheme rows + ``{article_code: scheme_id}``.

        Builds the OCD code-scheme body per base article: ``@`` for each
        character of the base article number, then a ``<Class>:<Property>`` token
        for every coded config/option property (Visual classes excluded). Property
        tokens are separated from one another by a literal space token - the
        grammar used in the manufacturer's own data.
        """
        # Coded config/option properties, as (class name, normalized identifier).
        codes = self._value_code_map(snapshot)
        pv_by: dict[str, list] = {}
        for pv in snapshot.property_values:
            if self._value_in_scope(ctx, pv.property_id, pv.id):
                pv_by.setdefault(str(pv.property_id), []).append(pv)
        ov_by: dict[str, list] = {}
        for ov in snapshot.option_values:
            if self._value_in_scope(ctx, ov.option_id, ov.id):
                ov_by.setdefault(str(ov.option_id), []).append(ov)

        prop_tokens: list[str] = []
        for cls in classes:
            if cls.name.lower().endswith("visual"):
                continue
            for a in cls.properties:
                values = pv_by.get(a.property_id) or ov_by.get(a.property_id) or []
                if any(codes.get(str(v.id)) for v in values):
                    prop_tokens.append(
                        f"{self._class_ident(ctx, cls.name)}:"
                        f"{self._property_ident(snapshot, a.property_name)}")

        # Intersperse a literal space token between consecutive property tokens.
        tokens: list[str] = []
        for i, tok in enumerate(prop_tokens):
            if i:
                tokens.append(" ")
            tokens.append(tok)

        rows: list[list[Any]] = []
        scheme_by_code: dict[str, str] = {}
        imported = self._imported_schemes(snapshot)
        written: set[str] = set()
        # An article the MDB holds without a scheme keeps none; only new articles get a generated one.
        held = set(by_code(snapshot, "article_series")) if "article_schemes" in source_of(snapshot) else set()
        for code in self._base_codes(snapshot, ctx.get("selected_article_ids")):
            if code in imported:
                name, values = imported[code]
                scheme_by_code[code] = name
                if name not in written:
                    written.add(name)
                    rows.append([ctx["program"], name, *values])
                continue
            if code in held:
                continue
            body = ",".join(["@"] * len(code) + tokens)
            scheme_id = code
            scheme_by_code[code] = scheme_id
            # SchemeID, Scheme(body), VarCodeSep, ValueSep, Visibility,
            # InVisibleChar, UnselectChar, Trim, MO_Sep, MO_Bracket.
            rows.append([ctx["program"], scheme_id, body, "", "", "0", "-", "X", True, "", ""])
        return rows, scheme_by_code

    @staticmethod
    def _imported_schemes(snapshot: Snapshot) -> dict[str, tuple[str, list[Any]]]:
        """``{base code: (scheme name, body and options)}`` as stored in the source MDB."""
        from services.code_scheme_service import (
            assigned_schemes, edited_bodies, imported_assignments,
        )

        schemes = by_code(snapshot, "code_schemes")
        for name, change in edited_bodies(snapshot).items():
            if name in schemes:
                schemes[name] = [[change["body"], *schemes[name][0][1:]]]
        return {
            code: (name, ["" if v is None else v for v in schemes[name][0]])
            for code, name in {**imported_assignments(snapshot), **assigned_schemes(snapshot)}.items()
            if name in schemes
        }

    @staticmethod
    def _active_price_lists(snapshot: Snapshot, ctx: dict[str, Any]) -> list[dict]:
        """The price lists driving the price export: the snapshot's defined lists
        (id/label/currency/validity), or - when none are defined - one default
        list PER CURRENCY actually priced. OCD requires a price list to be
        single-currency, so a multi-currency snapshot must never share one list.
        """
        defined = getattr(snapshot, "price_lists", None) or []
        if defined:
            # The price-list file is shared across series, so an MDB's numeric list ids are
            # exported under their (unique) labels.
            from_mdb = bool(source_of(snapshot))
            return [
                {
                    "source_id": str(pl.id),
                    "id": (pl.label or pl.id) if from_mdb else pl.id,
                    "label": pl.label or pl.id,
                    "currency": (pl.currency or "").upper(),
                    "date_from": pl.date_from or "",
                    "date_to": pl.date_to or "",
                }
                for pl in defined
            ]
        pid = ctx["price_list"]
        currencies = sorted({
            (r.currency or "").upper()
            for r in snapshot.price_records if (r.currency or "").strip()
        })
        if len(currencies) <= 1:
            cur = currencies[0] if currencies else ""
            return [{"id": pid, "label": pid, "currency": cur,
                     "date_from": "", "date_to": ""}]
        return [
            {"id": f"{pid}_{cur}", "label": f"{pid} {cur}", "currency": cur,
             "date_from": "", "date_to": ""}
            for cur in currencies
        ]

    def _prices(
        self, snapshot: Snapshot, ctx: dict[str, Any], price_lists: list[dict]
    ) -> list[list[Any]]:
        """xocd_price rows from ``snapshot.price_records``, emitted once per price
        list: a list with a currency takes only its currency's records and stamps
        the list's validity window; the fallback list (no currency) takes every
        record with its source dates. Global rows use ``*`` for ArticleID."""
        rows: list[list[Any]] = []
        # Article-level rows follow the exported base articles; global rows are package-level
        # (the OCD export keeps every one), so they are not narrowed here.
        priced_bases = (set(self._base_codes(snapshot, ctx["selected_article_ids"]))
                        if ctx.get("selected_article_ids") is not None else None)
        own_ids = {pl.get("source_id") for pl in price_lists}
        for price_list in price_lists:
            want = price_list["currency"]
            for rec in snapshot.price_records:
                # An imported record belongs to exactly one list; a computed one to its currency's.
                own = str(getattr(rec, "price_list_id", "") or "")
                own = own if own in own_ids else ""
                if own:
                    if own != price_list.get("source_id"):
                        continue
                elif want and (rec.currency or "").upper() != want:
                    continue
                if not math.isfinite(float(rec.value or 0)) or (not own and not float(rec.value or 0)):
                    continue  # the incremental price export writes no zero / non-finite price
                if (priced_bases is not None and not getattr(rec, "is_global", False)
                        and (rec.article_code or "") not in priced_bases):
                    continue  # price for an article outside the export (as the OCD export skips it)
                article = "*" if getattr(rec, "is_global", False) else (rec.article_code or "")
                level = (rec.level or "B").strip() or "B"
                fix = level in ("B", "X")  # base/extra = fix amount; D = percentage
                # Per-list validity when the list defines it; else the record's
                # own dates, falling back to the broad "always valid" range.
                list_from, list_to = price_list["date_from"], price_list["date_to"]
                if own:  # an imported row's own dates are authoritative
                    list_from = "" if rec.valid_from else list_from
                    list_to = "" if rec.valid_to else list_to
                date_from = list_from or self._ocd_date(rec.valid_from, _DATE_MIN)
                date_to = list_to or self._ocd_date(rec.valid_to, _DATE_MAX)
                rows.append([
                    ctx["program"], price_list["id"], article, rec.variant_condition or "",
                    "S", level, "", self._price_text_id(ctx, rec), rec.value, fix, rec.currency or "",
                    date_from, date_to, getattr(rec, "rounding", "") or "",
                ])
        return rows

    def _price_text_id(self, ctx: dict[str, Any], rec) -> str:
        """The surcharge text of an upcharge price (named by its option id), only when that text is exported."""
        names = getattr(ctx.get("_snapshot"), "price_text_names_by_id", None) or {}
        linked = names.get(str(getattr(rec, "text_id", "") or ""))
        if linked:
            return self._text_id(ctx, ("price",), linked)
        vc = rec.variant_condition or ""
        service = getattr(self.context, "price_update_service", None)
        if "=" not in vc or service is None:
            return ""
        try:
            _, option_id, _ = service._lookup_key(bool(getattr(rec, "is_global", False)), rec.article_code or "", vc)
        except Exception:
            return ""
        return self._text_id(ctx, ("price",), option_id) if option_id else ""

    def _packaging(self, snapshot: Snapshot, ctx: dict[str, Any]) -> list[list[Any]]:
        """xocd_packaging rows from base-article dimensions/weight/volume, where
        present (UN/ECE units: MMT=mm, LTR=litre, KGM=kg)."""
        by_code: dict[str, Any] = {}
        for a in snapshot.articles:
            if a.code and a.code not in by_code:
                by_code[a.code] = a
        rows: list[list[Any]] = []
        for code in self._base_codes(snapshot, ctx.get("selected_article_ids")):
            art = by_code.get(code)
            if art is None:
                continue
            w, h, d, vol, wt = art.width, art.height, art.depth, art.volume_l, art.weight_kg
            if not any(v for v in (w, h, d, vol, wt)):
                continue
            dim_unit = "MMT" if any(v for v in (w, h, d)) else ""
            rows.append([
                ctx["program"], code, "", w or "", h or "", d or "", dim_unit,
                vol or "", "LTR" if vol else "", "", wt or "", "KGM" if wt else "",
                "", "",
            ])
        return rows

    def _value_table_outputs(
        self, snapshot: Snapshot, out: Path, ctx: dict[str, Any]
    ) -> list[tuple[Path, bytes, int]]:
        """``(path, content, line count)`` of each value combination table, ``<Program>_<name>_tbl.csv``
        (the OCD ``LineNr;PROP;VAL`` format, one file per series+table)."""
        svc = self.context.engineering_value_table_service
        tables = ctx["scoped_tables"] if ctx.get("scoped_tables") is not None else svc.ensure_value_tables(snapshot)
        outputs: list[tuple[Path, bytes, int]] = []
        for table in tables:
            csv_rows = svc.to_csv_rows(table)
            text = _LINEEND.join(csv_rows)
            if csv_rows:
                text += _LINEEND
            outputs.append((out / f"{ctx['program']}_{table.name}_tbl.csv", text.encode(_ENCODING), len(csv_rows)))
        return outputs

    def _write_value_tables(
        self, snapshot: Snapshot, out: Path, ctx: dict[str, Any], result: XocdExportResult
    ) -> None:
        """Write each value combination table directly (the staged export uses :meth:`_value_table_outputs`)."""
        for path, data, count in self._value_table_outputs(snapshot, out, ctx):
            try:
                path.write_bytes(data)
                result.files[path.name] = count
            except OSError as exc:
                result.error = f"{path.name}: {exc}"

    def _version_bytes(self, snapshot: Snapshot | None = None) -> bytes:
        """The package-wide ``xocd_version.csv`` (single row): OCD format version + relation-coding
        language layer + validity + region (the master distribution region, OFML standard ``ANY``)."""
        region = self.context.distribution_region_service.master_region_code()
        # FormatVersion, RelCoding, DataVersion, DateFrom, DateTo, Region,
        # VarCondVar, PlaceHolderOn, Tables, Comment.
        # The data version is the working copy's product version (set by the user, else the MDB's).
        from services.working_copy_pricing import current_version

        row = ["4.2", "OCD_4", current_version(snapshot) or "1.0.0", _DATE_MIN, _DATE_MAX, region, "", False, "", ""]
        buffer = io.StringIO(newline="")
        csv.writer(buffer, delimiter=_DELIM, lineterminator=_LINEEND).writerow([self._fmt(v) for v in row])
        return buffer.getvalue().encode(_ENCODING)

    def _write_version(self, out: Path, result: XocdExportResult) -> None:
        path = out / "xocd_version.csv"
        try:
            path.write_bytes(self._version_bytes())
            result.files[path.name] = 1
        except OSError as exc:
            result.error = f"{path.name}: {exc}"

    def _artbase(
        self, snapshot: Snapshot, ctx: dict[str, Any], classes: list
    ) -> list[list[Any]]:
        """xocd_artbase rows from ``build_art_base`` (per-base allowed values)."""
        art_base = art_base_for_export(
            snapshot, self.context.engineering_artbase_service.build_art_base(snapshot))
        if not art_base:
            return []
        # (token, prop) -> (class name, prop ident), so a base picks the class of
        # its OWN group when a property is shared across group classes.
        by_token_prop: dict[tuple[str, str], tuple[str, str]] = {}
        entity_meta: dict[str, tuple[str, str]] = {}
        for cls in classes:
            token = cls.name.rsplit("_", 1)[0]
            for a in cls.properties:
                ident = self._property_ident(snapshot, a.property_name)
                by_token_prop[(token, a.property_id)] = (cls.name, ident)
                entity_meta[a.property_id] = (cls.name, ident)
        token_by_base = self._group_token_by_base(snapshot, classes)
        codes = self._value_code_map(snapshot)
        rows: list[list[Any]] = []
        seen: set[tuple[str, str, str, str]] = set()
        selected_bases = (set(self._base_codes(snapshot, ctx["selected_article_ids"]))
                          if ctx.get("selected_article_ids") is not None else None)
        for base_code, prop_map in art_base.items():
            if selected_bases is not None and base_code not in selected_bases:
                continue
            token = token_by_base.get(base_code)
            for prop_id, value_ids in prop_map.items():
                meta = by_token_prop.get((token, prop_id)) or entity_meta.get(prop_id)
                if meta is None:
                    continue
                class_name, prop_name = meta
                for value_id in value_ids:
                    code = codes.get(str(value_id), "")
                    if not code or not self._value_in_scope(ctx, prop_id, value_id):
                        continue
                    exported_class = self._class_ident(ctx, class_name)
                    key = (base_code, exported_class, prop_name, code)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append([ctx["program"], "", base_code, exported_class, prop_name, code])
        return rows

    # -- Text (description) tables --------------------------------------

    def _text_files(
        self, snapshot: Snapshot, ctx: dict[str, Any]
    ) -> dict[str, list[list[Any]]]:
        """Per-type description files. One row per (TextID, language, line):
        ``[Program, TextCat, TextID, Language, LineNr, TextLine]`` with each
        text split into <= 80-character lines."""
        blocks = self.context.engineering_text_service.ensure_text_blocks(snapshot)
        files: dict[str, list[list[Any]]] = {}
        refs = ctx.get("text_refs")
        for block in blocks:
            filename = _TEXT_FILES.get(block.type_code)
            if filename is None:
                continue
            if refs is not None and (block.type_code, str(block.name).casefold()) not in refs:
                continue
            rows = files.setdefault(filename, [])
            for lang in self.context.engineering_text_service.languages_for_blocks(blocks):
                text = block.get_language(lang) or ""
                if not text:
                    continue
                line_nr = 1
                for physical in text.splitlines() or [text]:
                    chunk = physical
                    while len(chunk) > _TEXT_LINE_MAX:
                        rows.append([ctx["program"], ctx["text_category"], block.name,
                                     lang, line_nr, chunk[:_TEXT_LINE_MAX]])
                        line_nr += 1
                        chunk = chunk[_TEXT_LINE_MAX:]
                    rows.append([ctx["program"], ctx["text_category"], block.name,
                                 lang, line_nr, chunk])
                    line_nr += 1
        return files
