"""Standalone valid-SKU generation over one OCD repository folder (``<range>/<region>/<version>/db``).

Pure orchestration of the existing engine pieces - no snapshot, no PDM, no pCon plugin:

    OcdCsvLoader (CSV + ``pdata.*.inp_descr`` schemas)  -> OcdDataset
    build_article_model                                  -> ArticleModel
    ConfigurationEngine.enumerate / finalize             -> valid configurations
    CodeSchemeEncoder                                    -> final article number
    PriceCalculator                                      -> price (needs currency + date)
    ofml_varcode                                         -> OBX ``ofmlvarcode``

User choices are *vary* (default), *shared*, *fixed* (one value) and *default* (the value flagged
``is_default``). Pinning (fixed/default) restricts a property's value list. *Shared* does not restrict anything:
the property stays free in the same enumeration, the engine's complete configurations are grouped by everything
that is not shared, each group becomes ONE SKU, and the group's engine-valid candidates are used to spread the
shared values over the SKUs as evenly as possible (see ``OcdArticleGenerator.generate``). Relations and
conditions are still evaluated by the engine, never approximated here.
"""
from __future__ import annotations

import dataclasses
import random
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping, Sequence

from services.ocd_engine import diagnostics as dg
from services.ocd_engine import fabric
from services.ocd_engine import model as m
from services.ocd_engine.catalogue import texts_by_number
from services.ocd_engine.codescheme_engine import CodeSchemeEncoder
from services.ocd_engine.configuration_engine import ConfigurationEngine, EnumerationLimits
from services.ocd_engine.csv_loader import OcdCsvLoader, OcdDataset, build_article_model
from services.ocd_engine.obx_serialization import ofml_varcode
from services.ocd_engine.pricing import PriceCalculator, PriceResult, PriceRow, ymd
from services.ocd_engine.resolved import ResolvedConfiguration
from services.ocd_engine.structure import ArticleStructure, trace_article

MODE_VARY = "vary"
MODE_FIXED = "fixed"
MODE_DEFAULT = "default"
MODE_SHARED = "shared"      # not enumerated: its valid values are distributed over the generated SKUs
MODE_MATCH = "match"        # not enumerated: always takes the value of ``PropertyRule.source``

#: Safety net against runaway enumeration; reaching it is reported, never silent.
MAX_NODES = 5_000_000

_RELATION_TYPES = {
    m.PRECONDITION: "precondition", m.SELECTION: "selection condition", m.ACTION: "action",
    m.CONSTRAINT: "constraint", m.REACTION: "reaction", m.POST_REACTION: "post-reaction",
}
_REQUIRED_TABLES = ("article", "property", "propertyvalue")


class GenerationError(Exception):
    """The repository or the request cannot be processed; the message is shown to the user."""


@dataclass(frozen=True)
class PropertyRule:
    key: str                          # PropertyInfo.key (``Class:Property``)
    mode: str = MODE_VARY
    value: str = ""                   # the OCD ``value_from`` for MODE_FIXED
    source: str = ""                  # the PropertyInfo.key a MODE_MATCH property follows
    must_values: tuple[str, ...] = ()  # shared values prioritized for coverage


def match_cycle(rules: Sequence["PropertyRule"]) -> list[str]:
    """The keys of one circular ``MODE_MATCH`` chain (``A -> B -> A``, a self-match is ``A -> A``); ``[]`` if none."""
    links = {r.key: r.source for r in rules if r.mode == MODE_MATCH}
    for start in links:
        path, current = [start], links.get(start)
        while current is not None:
            if current in path:
                return path[path.index(current):] + [current]
            path.append(current)
            current = links.get(current)
    return []


@dataclass(frozen=True)
class PropertyChoice:
    name: str
    label: str = ""
    candidate: bool = False        # the fabric/upholstery keyword search finds it (name or any language text)

    @property
    def display(self) -> str:
        return f"{self.name} - {self.label}" if self.label and self.label != self.name else self.name


@dataclass(frozen=True)
class RelationInfo:
    name: str
    kind: str                         # precondition, constraint, ...
    domain: str
    text: str


@dataclass(frozen=True)
class ValueInfo:
    value: str
    label: str = ""
    is_default: bool = False
    relations: tuple[RelationInfo, ...] = ()


@dataclass(frozen=True)
class PropertyInfo:
    key: str
    class_name: str
    name: str
    label: str
    scope: str
    values: tuple[ValueInfo, ...]
    relations: tuple[RelationInfo, ...] = ()
    restricted: bool = False          # values limited by the article's ArtBase
    usage: str = ""                   # workbench Usage (Graphic / Display / Configuration ...), "" when unknown

    @property
    def default_value(self) -> str | None:
        return next((v.value for v in self.values if v.is_default), None)


@dataclass(frozen=True)
class ArticleDescription:
    article_number: str
    label: str
    scheme_id: str
    properties: tuple[PropertyInfo, ...]
    relations: tuple[RelationInfo, ...] = ()
    warnings: tuple[str, ...] = ()


Labels = tuple[tuple[str, str], ...]      # ((language, text), ...)


@dataclass(frozen=True)
class SkuFeature:
    """One property of a SKU that has a visible value, with complete per-language labels.

    ``configurable`` is OCD scope ``C`` (OBX ``flags="1"``); derived/graphic scopes (R, RG, RV) are written by
    pCon as ``flags="0"`` features.
    """

    class_name: str
    name: str
    value: str
    code: str
    configurable: bool
    name_texts: Labels = ()
    value_texts: Labels = ()


@dataclass(frozen=True)
class SkuPriceComponent:
    """One price item (base or surcharge) of a SKU's sale price, named from ``ocd_pricetext``."""

    amount: Decimal
    percent: Decimal | None = None
    names: Labels = ()


@dataclass(frozen=True)
class PackageInfo:
    """Program metadata of an OCD repository folder (registry ``.cfg``), shared by all its SKUs."""

    manufacturer_name: str = ""
    manufacturer_names: Labels = ()
    series_name: str = ""
    prog_id: str = ""
    region: str = ""
    languages: tuple[str, ...] = ()
    catalog_id: str = ""
    catalog_version: str = ""


@dataclass(frozen=True)
class GeneratedSku:
    index: int
    base_article: str
    series_id: str
    final_article: str
    variant_code: str
    ofml_varcode: str
    configuration_text: str
    label: str = ""
    values: tuple[tuple[str, str, str, str], ...] = ()      # (class, property, value, code)
    variant_text: str = ""                                  # translated property/value labels for OBX Variant Text
    varconds: tuple[str, ...] = ()
    pricing_factors: tuple[tuple[str, float], ...] = ()
    scheme_id: str = ""
    price: Decimal | None = None
    currency: str = ""
    status: str = "ok"                                      # "ok" | "unpriced"
    message: str = ""
    #: every property with a visible value, all scopes, in model order (OBX ``features``)
    features: tuple[SkuFeature, ...] = ()
    #: pCon ``propVarCode``: every property of the article, ``VOID`` when it has no visible value
    prop_varcode: str = ""
    short_texts: Labels = ()
    long_texts: Labels = ()
    order_unit: str = ""
    #: OFML package of the article's ``oam_article2ofml`` type ("" = no OFML mapping: sales-only)
    pkg_name: str = ""
    package: PackageInfo | None = None
    price_components: tuple[SkuPriceComponent, ...] = ()


@dataclass
class GenerationOutcome:
    skus: list[GeneratedSku] = field(default_factory=list)
    nodes: int = 0
    pruned: int = 0
    invalid: int = 0                  # complete configurations rejected by the final relation check
    duplicates: int = 0               # valid configurations whose final article was already produced
    price_evaluations: int = 0        # distinct price keys looked up in the price table
    price_reused: int = 0             # SKUs priced from an earlier lookup with the same price key
    configurations: int = 0           # complete configurations the engine produced (before validation/dedup)
    selected_articles: tuple[str, ...] = ()
    truncated_articles: list[str] = field(default_factory=list)
    inert_properties: tuple[str, ...] = ()   # read-only properties enumerated with one value only
    #: price-relation work: configurations finalised, relations actually executed, and the result-cache counters
    price_relation_stats: dict[str, int] = field(default_factory=dict)
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)
    #: one line per fabric colour decision (selected type, mechanism, candidates, rejections, chosen colour and why)
    fabric_notes: list[str] = field(default_factory=list)

    @property
    def exportable(self) -> list[GeneratedSku]:
        return [s for s in self.skus if s.price is not None]

    @property
    def unpriced(self) -> int:
        return sum(1 for s in self.skus if s.price is None)


def _relation_infos(relations) -> tuple[RelationInfo, ...]:
    return tuple(RelationInfo(r.name, _RELATION_TYPES.get(r.rel_type, str(r.rel_type)), r.domain, r.text)
                 for r in relations)


def price_key(article_number: str, varconds: Sequence[str], factors: Mapping[str, float]) -> tuple:
    """Everything a price lookup reads from a configuration, normalised exactly as ``PriceCalculator.price`` does.

    The price is a function of the article, the variant conditions its price relations assigned and their
    factors; the date, currency, type and quantity are fixed for one generation. Configurations that differ
    only in values the price relations do not read (e.g. a colour) share this key, so their price is looked up
    once. The key comes from the evaluated relations, never from property or value names.
    """
    return ResolvedConfiguration.of(article_number, varconds, factors).price_key


def configuration_text(assignments) -> str:
    return "; ".join(f"{a.prop.name}={a.value.value}" for a in assignments
                     if a.value is not None and not a.hidden)


class OcdArticleGenerator:
    """One repository folder: describe articles, enumerate valid SKUs, price them."""

    def __init__(self, db_dir: str | Path, *, loader: OcdCsvLoader | None = None) -> None:
        self.db_dir = Path(db_dir)
        self._loader = loader or OcdCsvLoader()
        self._dataset: OcdDataset | None = None
        self._calculator: PriceCalculator | None = None
        self._texts: dict[str, dict[str, str]] = {}
        self._multi_texts: dict[str, dict] = {}
        self._languages: tuple[str, ...] | None = None
        self._package: PackageInfo | None = None
        self._oam: dict[str, str] | None = None
        self._textnrs: tuple[dict, dict] | None = None

    # ------------------------------------------------------------------ data
    @property
    def dataset(self) -> OcdDataset:
        if self._dataset is None:
            if not self.db_dir.is_dir():
                raise GenerationError(f"OCD data folder not found: {self.db_dir}")
            try:
                dataset = self._loader.load(self.db_dir)
                dataset._index()
            except (OSError, UnicodeDecodeError, ValueError, KeyError) as exc:
                raise GenerationError(f"Cannot read the OCD data in {self.db_dir}: {exc}") from exc
            missing = [t for t in _REQUIRED_TABLES if t not in dataset.tables]
            if missing:
                raise GenerationError(
                    f"{self.db_dir} has no data for table(s): {', '.join('ocd_' + t for t in missing)}.")
            self._dataset = dataset
        return self._dataset

    def _text(self, table: str, number: str) -> str:
        if table not in self._texts:
            self._texts[table] = texts_by_number(self.dataset.tables.get(table, []))
        return self._texts[table].get((number or "").strip(), "")

    _TEXT_TABLES = ("artshorttext", "artlongtext", "propertytext", "propvaluetext", "pricetext")

    def _labels(self, table: str, number: str, *, separator: str = " ") -> Labels:
        """Every language of one text, lines joined in ``line_nr`` order; ``()`` when it has none."""
        cache = self._multi_texts.get(table)
        if cache is None:
            lines: dict[str, dict[str, list[tuple[int, str]]]] = {}
            for row in self.dataset.tables.get(table, []):
                try:
                    line = int((row.get("line_nr") or "0").strip() or 0)
                except ValueError:
                    line = 0
                lines.setdefault((row.get("textnr") or "").strip(), {}).setdefault(
                    (row.get("language") or "").strip().lower(), []).append((line, row.get("text") or ""))
            cache = self._multi_texts[table] = {
                number_: {lang: sorted(parts) for lang, parts in per_lang.items()}
                for number_, per_lang in lines.items()}
        found = cache.get((number or "").strip(), {})
        # Texts are kept exactly as authored (pCon copies them verbatim, trailing blanks included).
        return tuple((lang, separator.join(t for _, t in parts if t.strip())) for lang, parts in sorted(found.items()))

    def _text_numbers(self) -> tuple[dict, dict]:
        """``(class, property) -> prop_textnr`` and ``(class, property, value) -> pval_textnr``."""
        if self._textnrs is None:
            dataset = self.dataset
            self._textnrs = (
                {(r["prop_class"], r["property"]): r.get("prop_textnr", "")
                 for rows in dataset.properties.values() for r in rows},
                {(r["prop_class"], r["property"], r["value_from"]): r.get("pval_textnr", "")
                 for rows in dataset.values.values() for r in rows},
            )
        return self._textnrs

    @property
    def languages(self) -> tuple[str, ...]:
        """Catalogue languages: the registry's ``languages`` when known, else every language the texts use."""
        if self._languages is None:
            package = self.package_info()
            found = set(package.languages) if package.languages else {
                (r.get("language") or "").strip().lower()
                for table in self._TEXT_TABLES for r in self.dataset.tables.get(table, [])}
            self._languages = tuple(sorted(found - {""}))
        return self._languages

    def _complete(self, labels: Labels, fallback: str) -> Labels:
        """One text per catalogue language; a language without text shows the raw identifier, as pCon does."""
        given = dict(labels)
        languages = self.languages or tuple(given) or ("en",)
        return tuple((lang, given.get(lang) or fallback) for lang in languages)

    def _registry_path(self, program: str, region: str, version: str) -> Path | None:
        # <repository>/<manufacturer>/<program>/<region>/<version>/db  ->  <repository>/registry/<mfr>_<program>_...
        parents = self.db_dir.parents          # [0] version, [1] region, [2] program, [3] manufacturer, [4] repository
        if len(parents) < 5:
            return None
        manufacturer = parents[3].name
        path = parents[4] / "registry" / f"{manufacturer}_{program}_{region}_{version}.cfg"
        return path if path.is_file() else None

    @staticmethod
    def _read_cfg(path: Path | None) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        values: dict[str, str] = {}
        sections: dict[str, dict[str, str]] = {}
        if path is None:
            return values, sections
        current = values
        try:
            lines = path.read_text(encoding="latin-1").splitlines()
        except OSError:
            return values, sections
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = sections.setdefault(line[1:-1].strip().lower(), {})
                continue
            key, sep, value = line.partition("=")
            if sep:
                current[key.strip()] = value.strip()
        return values, sections

    def package_info(self) -> PackageInfo:
        """Manufacturer/series names, program id, region and linked catalogue from the repository registry."""
        if self._package is None:
            parents = self.db_dir.parents
            program, region, version = ((parents[2].name, parents[1].name, parents[0].name)
                                        if len(parents) >= 3 else ("", "", ""))
            cfg, sections = self._read_cfg(self._registry_path(program, region, version))
            manufacturer = cfg.get("manufacturer", "")
            catalog_id = catalog_version = ""
            catalog = next((c for c in cfg.get("catalogs", "").split(";") if c.strip("::")), "")
            parts = [p for p in catalog.split("::") if p]
            if len(parts) >= 2:
                catalog_id = "@" + "_".join(parts[:2])
                catalog_cfg, _ = self._read_cfg(self._registry_path(parts[1], region, version))
                catalog_version = catalog_cfg.get("release_version", "")
            self._package = PackageInfo(
                manufacturer_name=cfg.get("manufacturer_name", ""),
                manufacturer_names=tuple(sorted((lang, s["manufacturer_name"]) for lang, s in sections.items()
                                                if s.get("manufacturer_name"))),
                series_name=cfg.get("program_name", ""),
                prog_id=f"@{manufacturer}_{cfg.get('program', program)}" if manufacturer else "",
                region=cfg.get("distribution_region", "") or region,
                languages=tuple(x.strip().lower() for x in cfg.get("languages", "").split(";") if x.strip()),
                catalog_id=catalog_id, catalog_version=catalog_version,
            )
        return self._package

    def _ofml_package(self, article_number: str) -> str:
        """OFML package of the article's ``oam_article2ofml`` type (``::ofml::oi::OiOdbPlElement`` -> ``::ofml::oi``)."""
        if self._oam is None:
            self._oam = {}
            path = self.db_dir.parent / "oam" / "oam_article2ofml.csv"
            try:
                for line in path.read_text(encoding="latin-1").splitlines():
                    fields = [f.strip() for f in line.split(";")]
                    if len(fields) >= 2 and fields[0] and fields[1]:
                        self._oam.setdefault(fields[0], fields[1].rsplit("::", 1)[0])
            except OSError:
                pass
        return self._oam.get(article_number, "")

    def _price_components(self, priced: PriceResult | None) -> tuple[SkuPriceComponent, ...]:
        """Sale price items as pCon lists them; none for a base-only price (as in the reference files)."""
        if priced is None or priced.total is None:
            return ()
        percentages = priced.percentages()
        if not percentages:
            return ()
        return tuple(
            SkuPriceComponent(amount=c.amount, percent=pct,
                              names=self._labels("pricetext", c.row.text_id) if c.row.text_id else ())
            for c, (_, pct) in zip(priced.components, percentages))

    @staticmethod
    def _prop_token(text: str) -> str:
        """OFML symbol form used by ``propVarCode``: ``_`` doubled, a leading digit prefixed with ``_``."""
        text = text.replace("_", "__")
        return "_" + text if text[:1].isdigit() else text

    def currencies(self) -> list[str]:
        """Currencies that occur in the price table, sorted."""
        return sorted({(r.get("currency") or "").strip().upper()
                       for r in self.dataset.tables.get("price", [])} - {""})

    def price_diagnostics(self, article_number: str, *, varconds: Sequence[str] = (), currency: str = "",
                          price_date: str, factors: Mapping[str, float] | None = None) -> list[str]:
        """Compact account of why an article/configuration does or does not get a price.

        Names the repository folder and price file, what the table holds for the article (types,
        currencies, date windows), the variant-condition keys the lookup uses, and for every key the
        candidate rows before and after each filter. Never lists the table itself.
        """
        currency = self.resolve_currency(currency)
        if not ymd(price_date):
            raise GenerationError("A price date is required.")
        calculator = self._price_calculator()
        rows = self.dataset.tables.get("price", [])
        price_file = self.db_dir / "ocd_price.csv"
        header = [f"repository folder: {self.db_dir}",
                  f"price table: {price_file if price_file.is_file() else '(no ocd_price.csv)'}, {len(rows)} row(s) loaded"]
        diagnosis = calculator.diagnose(article_number, varconds, price_date=price_date, currency=currency)
        priced = calculator.price(article_number, varconds, price_date=price_date, currency=currency,
                                   factors=dict(factors or {}))
        verdict = (f"result: {priced.total} {currency}" if priced.total is not None else
                   "result: unpriced - " + next((d.message for d in priced.diagnostics
                                                 if d.severity is dg.Severity.ERROR), "no price could be resolved"))
        notes = [d.message for d in priced.diagnostics if d.code == dg.PRICE_FROM_EXTRA_CHARGES]
        return header + diagnosis.lines() + notes + [verdict]

    def _build_model(self, article_number: str) -> m.ArticleModel:
        try:
            model = build_article_model(self.dataset, article_number)
        except (ValueError, KeyError) as exc:
            raise GenerationError(f"Malformed OCD data for article {article_number}: {exc}") from exc
        if model is None:
            raise GenerationError(f"Article {article_number} is not in {self.db_dir}.")
        return model

    # -------------------------------------------------------------- inspection
    def structure(self, article_number: str) -> ArticleStructure:
        """Base article -> encoding -> classes -> properties -> values, without enumerating."""
        self.dataset
        found = trace_article(self._dataset, article_number)
        if found is None:
            raise GenerationError(f"Article {article_number} is not in {self.db_dir}.")
        return found

    def describe(self, article_number: str) -> ArticleDescription:
        model = self._build_model(article_number)
        dataset = self.dataset
        article = dataset.articles[article_number]
        defaults = {
            (r["prop_class"], r["property"], r["value_from"]): r.get("is_default", "").strip() == "1"
            for rows in dataset.values.values() for r in rows
        }
        label_rows = {(r["prop_class"], r["property"]): r["prop_textnr"]
                      for rows in dataset.properties.values() for r in rows}
        # Usage: an explicit ``usage`` column when the repository carries one; otherwise the exporter's own
        # Graphic -> scope RG mapping. Display has no OCD scope, so it needs the explicit column.
        usage_by_property = {
            (r["prop_class"], r["property"]):
                (r.get("usage") or ("Graphic" if (r.get("scope") or "").strip().upper() == "RG" else "")).strip()
            for rows in dataset.properties.values() for r in rows
        }
        value_text = {(r["prop_class"], r["property"], r["value_from"]): r.get("pval_textnr", "")
                      for rows in dataset.values.values() for r in rows}
        properties = []
        for prop in model.properties:
            allowed = prop.allowed_keys
            values = tuple(
                ValueInfo(
                    value=v.value,
                    label=self._text("propvaluetext", value_text.get((prop.class_name, prop.name, v.value), "")),
                    is_default=defaults.get((prop.class_name, prop.name, v.value), False),
                    relations=_relation_infos(v.relations),
                )
                for v in prop.values if allowed is None or v.key in allowed
            )
            properties.append(PropertyInfo(
                key=prop.key, class_name=prop.class_name, name=prop.name,
                label=self._text("propertytext", label_rows.get((prop.class_name, prop.name), "")),
                scope=prop.scope, values=values, relations=_relation_infos(prop.relations),
                restricted=allowed is not None,
                usage=usage_by_property.get((prop.class_name, prop.name), ""),
            ))
        notes = tuple(str(d) for d in dataset.sink if d.article in ("", article_number)
                      and d.severity is not dg.Severity.INFO)
        return ArticleDescription(
            article_number=article_number, label=self._text("artshorttext", article.get("short_textnr", "")),
            scheme_id=model.scheme_id, properties=tuple(properties),
            relations=_relation_infos(model.article_relations), warnings=notes,
        )

    @staticmethod
    def estimate(properties: Sequence[PropertyInfo], rules: Sequence[PropertyRule] = ()) -> tuple[int, int]:
        """``(varied properties, naive upper bound)``: product of the value counts of varied properties."""
        pinned = {r.key for r in rules if r.mode != MODE_VARY}      # fixed, default and shared never multiply
        varied, bound = 0, 1
        for prop in properties:
            if prop.key in pinned or not prop.values:
                continue
            varied += 1
            bound *= len(prop.values)
        return varied, bound

    def fabric_property_choices(self, article_numbers: Sequence[str]) -> list["PropertyChoice"]:
        """Properties of the given articles for the one manual fabric-property selector.

        Read from the loaded tables only (no model is built): every property of the articles' classes that has
        values, once per name, with its Property-text label (preferred language) and whether the keyword search
        already finds it. Nothing here decides a property's role."""
        dataset = self.dataset
        seen: dict[str, PropertyChoice] = {}
        for number in article_numbers:
            for class_row in sorted(dataset.classes.get(number, []), key=lambda r: int(r["pos_class"] or 0)):
                for row in sorted(dataset.properties.get(class_row["prop_class"], []),
                                  key=lambda r: int(r["pos_prop"] or 0)):
                    name = row["property"]
                    if name.upper() in {k.upper() for k in seen} or not dataset.values.get((class_row["prop_class"], name)):
                        continue
                    labels = dataset.property_labels.get((row.get("prop_textnr") or "").strip(), ())
                    probe = m.PropertyDef(key=name, name=name, labels=tuple(labels))
                    seen[name] = PropertyChoice(name, self._text("propertytext", row.get("prop_textnr", "")),
                                                fabric.is_candidate(probe))
        return list(seen.values())

    # ---------------------------------------------------------------- generation
    def _apply_rules(self, model: m.ArticleModel, rules: Sequence[PropertyRule], warnings: list[str]):
        """``(restricted model, keys of the pinned properties)``."""
        by_key = {r.key: r for r in rules if r.mode not in (MODE_VARY, MODE_SHARED, MODE_MATCH)}
        if not by_key:
            return model, frozenset()
        known = {p.key for p in model.properties}
        for key in by_key.keys() - known:
            warnings.append(f"{model.base_code}: property {key} is not offered by this article; rule skipped.")
        properties, pinned = [], set()
        for prop in model.properties:
            rule = by_key.get(prop.key)
            if rule is None:
                properties.append(prop)
                continue
            allowed = [v for v in prop.values if prop.allowed_keys is None or v.key in prop.allowed_keys]
            if rule.mode == MODE_FIXED:
                wanted = rule.value
            elif rule.mode == MODE_DEFAULT:
                wanted = self._default_value(prop)
                if wanted is None:
                    warnings.append(f"{model.base_code}: {prop.name} has no default value; it is varied.")
                    properties.append(prop)
                    continue
            else:
                raise GenerationError(f"Unknown rule mode {rule.mode!r} for {rule.key}.")
            kept = tuple(v for v in allowed if v.value == wanted)
            if not kept:
                raise GenerationError(
                    f"Value {wanted!r} is not offered for {prop.name} of article {model.base_code}.")
            properties.append(dataclasses.replace(prop, values=kept))
            pinned.add(prop.key)
        return dataclasses.replace(model, properties=tuple(properties)), frozenset(pinned)

    def _default_value(self, prop: m.PropertyDef) -> str | None:
        for row in self.dataset.values.get((prop.class_name, prop.name), []):
            if row.get("is_default", "").strip() == "1" and row["op_from"].upper() == "EQ":
                return row["value_from"]
        return None

    def _price_calculator(self) -> PriceCalculator:
        if self._calculator is None:
            try:
                self._calculator = PriceCalculator(
                    [PriceRow.from_csv(r) for r in self.dataset.tables.get("price", [])])
            except (InvalidOperation, ValueError, KeyError) as exc:
                raise GenerationError(f"Malformed price table in {self.db_dir}: {exc}") from exc
        return self._calculator

    def resolve_currency(self, currency: str) -> str:
        currency = (currency or "").strip().upper()
        if currency:
            return currency
        available = self.currencies()
        if len(available) == 1:
            return available[0]
        raise GenerationError(
            "Choose a currency" + (f" ({', '.join(available)})." if available else "; the repository has no prices."))

    def generate(self, article_numbers: Sequence[str], rules: Sequence[PropertyRule] = (), *,
                 currency: str = "", price_date: str = "", price: bool = True,
                 max_configurations: None = None, fabric_default_only: bool = True, fabric_property: str = "",
                 shared_fabric: bool = False, reporter=None, price_relation_cache: bool = True,
                 price_cache_verify_every: int = 0, distribution_seed: int = 0) -> GenerationOutcome:
        """Every valid, unique SKU of ``article_numbers``; ``OperationCancelled`` propagates on cancel.

        ``MODE_SHARED`` rules: those properties do not create SKUs. The engine enumerates them together with the
        varying ones; configurations are grouped by every non-shared assignment (the *varying space*), one group
        is one SKU, and for each group the candidate whose shared values are least used so far is finalised,
        encoded and kept (ties are broken by a generator seeded with ``distribution_seed`` and the article, so
        the result is reproducible). Every kept configuration was produced by the engine and passed ``finalize``,
        so a shared value is never incompatible with its SKU. A shared fabric colour keeps the engine's
        automatic one-colour resolution: each candidate carries the colour the engine resolved for its type.

        ``fabric_property`` is the one optional manual choice (a property name, ``""`` = automatic discovery): it feeds
        the same resolver, and a choice that cannot be resolved raises :class:`GenerationError` before anything is
        enumerated, so every colour is never silently expanded.

        ``shared_fabric`` (default off - Betwixt has identical Back/Seat type lists and is generated independently): fabric positions that offer the same fabric types (e.g. Back/Arms and Seat) are
        one choice - every configuration carries the same type and colour in each of them (see
        :class:`~services.ocd_engine.configuration_engine.ConfigurationEngine`). ``False`` enumerates each position
        independently (the default).

        ``price_relation_cache`` (default on) memoises the price-relation run per distinct relation input within
        this call; ``False`` evaluates every relation for every configuration as before. The SKUs, prices and
        diagnostics are identical either way. ``price_cache_verify_every`` is for benchmarking (see
        :class:`~services.ocd_engine.varcond_engine.VarcondEngine`).

        There is no SKU cap: ``max_configurations`` exists so callers state "unlimited" explicitly and
        anything but ``None`` is refused rather than silently ignored.
        """
        if max_configurations is not None:
            raise GenerationError("SKU generation is not capped; max_configurations must be None.")
        if not article_numbers:
            raise GenerationError("Select at least one article.")
        links = {r.key: r.source for r in rules if r.mode == MODE_MATCH}
        if not all(links.values()):
            raise GenerationError("A Match property needs a source property: "
                                  + ", ".join(k for k, v in links.items() if not v) + ".")
        if match_cycle(rules):
            raise GenerationError("Circular matching: " + " -> ".join(match_cycle(rules)) + ".")
        rule_of = {r.key: r for r in rules}

        def match_root(key: str) -> str:
            while key in links:
                key = links[key]
            return key
        if price:
            if not ymd(price_date):
                raise GenerationError("A price date is required.")
            currency = self.resolve_currency(currency)
            calculator = self._price_calculator()
        else:
            currency = ""
            calculator = None
        dataset = self.dataset
        outcome = GenerationOutcome(selected_articles=tuple(article_numbers))
        seen: dict[str, tuple] = {}        # final article -> price key of the configuration that produced it
        priced_by_key: dict[tuple, PriceResult] = {}
        conflicting: set[str] = set()
        sink = dg.DiagnosticSink()

        article_total = len(article_numbers)
        for article_index, article_number in enumerate(article_numbers, 1):
            if reporter is not None:
                reporter.note(
                    f"Article {article_index}/{article_total}: {article_number} · starting; "
                    f"total so far: {outcome.configurations:,} configurations, "
                    f"{outcome.nodes:,} nodes, {len(outcome.skus):,} unique SKUs"
                )
            full_model = self._build_model(article_number)
            # Ties come from the unrestricted model: a pin narrows the type lists and must not switch a tie off.
            analysis = (fabric.analyse_shared_fabric(full_model, fabric.discover(full_model, fabric_property).schemes)
                        if shared_fabric else fabric.SharedFabricAnalysis())
            ties = analysis.ties
            model, pinned = self._apply_rules(full_model, rules, outcome.warnings)
            follow, usable = self._match_plan(model, links, outcome.warnings)
            if not usable:
                if reporter is not None:
                    reporter.advance(f"{article_number}: not generated (a match cannot be resolved)")
                continue
            scheme = dataset.code_scheme(model.scheme_id)
            encoder = CodeSchemeEncoder(scheme) if scheme is not None else None
            if encoder is None:
                outcome.warnings.append(
                    f"{article_number}: no code scheme ({model.scheme_id or 'none'}); the base number is the final number.")
            identity = None if scheme is not None and scheme.is_predefined else                 ([scheme.scheme] if scheme is not None else [])
            def build_engine(default_only: bool, a=article_number):
                return ConfigurationEngine(
                    model, sink=sink, limits=EnumerationLimits(max_nodes=MAX_NODES), identity_texts=identity,
                    fabric_default_only=default_only, fabric_property=fabric_property,
                    shared_fabric=shared_fabric, fabric_ties=ties, fabric_tie_skips=analysis.skipped,
                    price_relation_cache=price_relation_cache, price_cache_verify_every=price_cache_verify_every,
                    follow=follow,
                    progress=(lambda st: reporter.note(
                        f"Article {article_index}/{article_total}: {a} · "
                        f"{st.emitted:,} configurations / {st.nodes:,} nodes; "
                        f"all selected so far: {outcome.configurations + st.emitted:,} configurations / "
                        f"{outcome.nodes + st.nodes:,} nodes / {len(outcome.skus):,} unique SKUs"
                    )) if reporter is not None else None)

            engine = build_engine(fabric_default_only)
            varied = {p.name_upper for p in model.properties
                      if any(r.mode == MODE_VARY and r.key == p.key for r in rules)} | set(follow) | set(follow.values())
            if fabric_default_only and engine._fabric_colours & varied:
                # The user explicitly varies a fabric colour property: the automatic "one colour per configuration"
                # reduction must not hide the values they asked for. Every property that is not varied is pinned to
                # one value by its rule, so keeping every valid colour multiplies nothing else.
                kept = sorted(engine._fabric_colours & varied)
                engine = build_engine(False)
                outcome.fabric_notes.append(f"{article_number}: fabric colour {', '.join(kept)} is varied by choice; "
                                            f"every valid colour is kept instead of the default one.")
            if engine.fabric_override_error:
                raise GenerationError(f"Fabric property {fabric_property!r} for {article_number}: "
                                      f"{engine.fabric_override_error}. Choose another property or Automatic.")
            if fabric_property and fabric_default_only and engine._fabric.override_missing:
                outcome.warnings.append(f"{article_number}: {engine._fabric.override_error}; automatic fabric "
                                        f"discovery was used.")
            series = (dataset.articles[article_number].get("series") or "").strip()
            label = self._text("artshorttext", dataset.articles[article_number].get("short_textnr", ""))
            produced = 0
            shared_keys = {r.key for r in rules if r.mode == MODE_SHARED}
            scored = frozenset(p.key for p in model.properties if p.key in shared_keys)
            # A property matched (directly or through a chain) to a shared one carries the shared value with it: it is
            # distributed together with its source and never a dimension of its own.
            followers = frozenset(p.key for p in model.properties if p.name_upper in follow
                                  and rule_of.get(match_root(p.key)) is not None
                                  and rule_of[match_root(p.key)].mode == MODE_SHARED)
            distributed = scored | followers
            unmatched = 0

            def candidates(engine=engine, pinned=pinned):
                nonlocal unmatched
                for config in engine.enumerate():
                    if any(a.value is None and not a.hidden for a in config.assignments if a.prop.key in pinned):
                        # The pinned value is excluded by the relations here; the engine would leave the
                        # property unassigned, which is not the configuration the user asked for.
                        outcome.invalid += 1
                        continue
                    if follow:
                        taken = {a.prop.name_upper: (a.value.value if a.value is not None else None)
                                 for a in config.assignments}
                        if any(taken.get(t) != taken.get(s) for t, s in follow.items()):
                            # e.g. the source is hidden here, so the follower was left free: not a match.
                            unmatched += 1
                            outcome.invalid += 1
                            continue
                    yield config

            def evaluate(config, engine=engine, encoder=encoder, article_number=article_number):
                """finalize + encode through the existing mechanisms; ``None`` = not a valid article."""
                result = engine.finalize(config.assignments)
                if not result.valid:
                    outcome.invalid += 1
                    return None
                if encoder is None:
                    return result, article_number, ""
                encoded = encoder.encode(article_number, engine.view(config.assignments, result.computed),
                                         sink, article_number)
                if encoded is None:
                    outcome.invalid += 1
                    return None
                return result, encoded.final_article, encoded.variant_code

            def emit(config, result, final, variant, model=model, engine=engine, article_number=article_number,
                     series=series, label=label):
                nonlocal produced
                resolved = ResolvedConfiguration.of(article_number, result.varconds, result.pricing_factors)
                key = resolved.price_key
                if final in seen:
                    outcome.duplicates += 1
                    if seen[final] != key and final not in conflicting:
                        # One number, two price states: the kept SKU's price is not the other's.
                        conflicting.add(final)
                        outcome.warnings.append(
                            f"{final}: configurations that share this final article have different price "
                            f"conditions ({seen[final][1]} vs {key[1]}); the first one is kept.")
                    return
                seen[final] = key
                priced = None
                if calculator is not None:
                    priced = priced_by_key.get(key)
                    if priced is None:
                        priced = priced_by_key[key] = calculator.price_resolved(
                            resolved, price_date=price_date, currency=currency)
                        outcome.price_evaluations += 1
                    else:
                        outcome.price_reused += 1
                outcome.skus.append(self._sku(
                    len(outcome.skus) + 1, article_number, series, label, final, variant, model, config, result,
                    priced))
                produced += 1
                if reporter is not None and produced % 500 == 0:
                    reporter.note(
                        f"Article {article_index}/{article_total}: {article_number} · "
                        f"{engine.stats.emitted:,} configurations / {engine.stats.nodes:,} nodes; "
                        f"all selected so far: {outcome.configurations + engine.stats.emitted:,} configurations / "
                        f"{outcome.nodes + engine.stats.nodes:,} nodes / {len(outcome.skus):,} unique SKUs"
                    )

            if not distributed:
                for config in candidates():
                    evaluated = evaluate(config)
                    if evaluated is not None:
                        emit(config, *evaluated)
            else:
                missing_must = self._distribute(candidates(), distributed, scored, evaluate, emit,
                                 f"{distribution_seed}:{article_number}",
                                 {r.key: set(r.must_values) for r in rules if r.mode == MODE_SHARED and r.must_values})
                for key, values in missing_must.items():
                    outcome.warnings.append(article_number + ": Must value(s) not covered for " + key + ": " + ", ".join(sorted(values)) + ".")
            if unmatched:
                outcome.warnings.append(f"{article_number}: {unmatched} configuration(s) were rejected because a matched "
                                        f"property could not take its source's value (the source has no value there).")
            outcome.fabric_notes.extend(f"{article_number}: {r.describe()}"
                                        for r in engine.fabric_resolutions.values() if r.selected)
            outcome.fabric_notes.extend(f"{article_number}: {tie.describe()}" for tie in engine.fabric_ties)
            outcome.fabric_notes.extend(f"{article_number}: {skip.describe()}" for skip in engine.fabric_tie_skips)
            outcome.nodes += engine.stats.nodes
            for name, count in engine.price_relation_stats.items():
                outcome.price_relation_stats[name] = outcome.price_relation_stats.get(name, 0) + count
            outcome.configurations += engine.stats.emitted
            outcome.inert_properties = tuple(dict.fromkeys(outcome.inert_properties + engine.stats.inert))
            outcome.pruned += engine.stats.pruned
            if engine.stats.truncated:
                outcome.truncated = True
                outcome.truncated_articles.append(article_number)
                outcome.warnings.append(f"{article_number}: {engine.stats.reason}; the result is incomplete.")
            if reporter is not None:
                reporter.advance(
                    f"Completed {article_index}/{article_total}: {article_number} · "
                    f"{produced:,} unique SKU(s); cumulative: {outcome.configurations:,} configurations, "
                    f"{outcome.nodes:,} nodes, {len(outcome.skus):,} unique SKUs"
                )
        outcome.warnings.extend(str(d) for d in sink if d.severity is not dg.Severity.INFO
                                and d.code != dg.ENUMERATION_TRUNCATED)
        if price and outcome.unpriced:
            outcome.warnings.append(
                f"{outcome.unpriced} SKU(s) have no price in {currency} on {price_date}; they are not exported.")
        return outcome

    @staticmethod
    def _distribute(configurations, distributed: frozenset, scored: frozenset, evaluate, emit, seed: str, must_values=None) -> dict:
        """Keep the normal varying-space rows, then add compatible rows for uncovered shared values."""
        must_values = must_values or {}
        groups: dict[tuple, list] = {}
        for config in configurations:
            key = tuple((a.prop.key, a.value.value if a.value is not None else None, a.hidden)
                        for a in config.assignments if a.prop.key not in distributed)
            groups.setdefault(key, []).append(config)
        if not groups:
            return {k: set(vals) for k, vals in must_values.items() if vals}

        rng = random.Random(seed)
        order = list(groups)
        rng.shuffle(order)
        usage: dict[str, Counter] = {k: Counter() for k in scored}
        universes: dict[str, set] = {k: set() for k in scored}
        evaluated: dict[int, object] = {}
        selected: dict[tuple, list] = {key: [] for key in groups}
        chosen: set[tuple] = set()

        def values(config):
            return tuple((a.prop.key, a.value.value if a.value is not None else None)
                         for a in config.assignments if a.prop.key in scored)

        def signature(config):
            return tuple((a.prop.key, a.value.value if a.value is not None else None, a.hidden)
                         for a in config.assignments)

        def check(config):
            ident = id(config)
            if ident not in evaluated:
                evaluated[ident] = evaluate(config)
            return evaluated[ident]

        # Record the actual engine-offered values and retain one valid candidate per varying combination.
        for options in groups.values():
            for config in options:
                for key, value in values(config):
                    if value is not None:
                        universes[key].add(value)

        def select(key, candidates, require_gain=False):
            best = None
            best_score = None
            for config in candidates:
                sig = signature(config)
                if sig in chosen:
                    continue
                shared = values(config)
                gain = sum(1 for prop, value in shared
                           if value is not None and value not in {v for v in covered[prop]})
                if require_gain and gain == 0:
                    continue
                result = check(config)
                if result is None:
                    continue
                projected = {prop: usage[prop].copy() for prop in scored}
                for prop, value in shared:
                    if value is not None:
                        projected[prop][value] += 1
                imbalance = sum(
                    sum(projected[prop][value] ** 2 for value in universes[prop])
                    for prop in scored
                )
                # Baseline rows must balance the full varying space; coverage is handled in the expansion pass.
                score = (imbalance, rng.random())
                if best is None or score < best_score:
                    best, best_score = (config, result, sig), score
            if best is None:
                return False
            config, result, sig = best
            selected[key].append((config, result))
            chosen.add(sig)
            for prop, value in values(config):
                if value is not None:
                    usage[prop][value] += 1
                    covered[prop].add(value)
            return True

        covered = {k: set() for k in scored}
        # One baseline row per varying combination.
        for key in order:
            select(key, groups[key])

        # Optimize the complete baseline assignment, rather than relying on one-row
        # improvements. Shared properties can be coupled by relations (e.g. Plug P2
        # requires Country E), so a balanced solution may require coordinated changes
        # across multiple varying combinations.
        def balance_score(counts):
            spreads = []
            squares = 0
            for prop in sorted(scored):
                vals = [counts[prop][value] for value in universes[prop]]
                spreads.append(max(vals, default=0) - min(vals, default=0))
                squares += sum(value * value for value in vals)
            return tuple(sorted(spreads, reverse=True)) + (squares,)

        def counts_for(assignment):
            counts = {prop: Counter() for prop in scored}
            for config, _ in assignment.values():
                for prop, value in values(config):
                    if value is not None:
                        counts[prop][value] += 1
            return counts

        # Seeded simulated annealing explores coordinated swaps while retaining exactly
        # one valid candidate for every varying-space group. Keep the best state found.
        assignment = {key: selected[key][0] for key in order if selected[key]}
        current_counts = counts_for(assignment)
        current_score = balance_score(current_counts)
        best_assignment = dict(assignment)
        best_score = current_score
        keys = list(assignment)
        if keys:
            for restart in range(8):
                if restart:
                    assignment = {}
                    for key in keys:
                        options = groups[key]
                        config = options[rng.randrange(len(options))]
                        result = check(config)
                        if result is not None:
                            assignment[key] = (config, result)
                    if len(assignment) != len(keys):
                        assignment = dict(best_assignment)
                current_counts = counts_for(assignment)
                current_score = balance_score(current_counts)
                temperature = max(1.0, len(keys) / 3)
                for step in range(max(300, len(keys) * 80)):
                    key = keys[rng.randrange(len(keys))]
                    options = groups[key]
                    config = options[rng.randrange(len(options))]
                    result = check(config)
                    if result is None or signature(config) == signature(assignment[key][0]):
                        temperature *= 0.995
                        continue
                    proposed = dict(assignment)
                    proposed[key] = (config, result)
                    proposed_counts = counts_for(proposed)
                    proposed_score = balance_score(proposed_counts)
                    # Compare the numeric objective; lexicographic spread remains the
                    # acceptance target, with controlled uphill moves to escape local minima.
                    current_value = sum(proposed_score[i] * (10 ** (len(proposed_score) - i - 1))
                                        for i in range(len(proposed_score)))
                    previous_value = sum(current_score[i] * (10 ** (len(current_score) - i - 1))
                                         for i in range(len(current_score)))
                    delta = current_value - previous_value
                    if proposed_score < current_score or rng.random() < min(1.0, __import__("math").exp(
                            max(-50.0, delta / max(temperature, 0.001)))):
                        assignment = proposed
                        current_counts = proposed_counts
                        current_score = proposed_score
                    if current_score < best_score:
                        best_assignment = dict(assignment)
                        best_score = current_score
                    temperature *= 0.995
                if not best_score or best_score[0] == 0:
                    break

            selected = {key: [best_assignment[key]] for key in best_assignment}
            usage = {prop: Counter() for prop in scored}
            for config, _ in best_assignment.values():
                for prop, value in values(config):
                    if value is not None:
                        usage[prop][value] += 1
            covered = {prop: set(usage[prop]) for prop in scored}

        # Add rows only to cover values that the baseline could not represent.
        while any(universes[key] - covered[key] for key in scored):
            best_key = None
            best_candidate = None
            best_score = None
            for key in order:
                for config in groups[key]:
                    sig = signature(config)
                    if sig in chosen:
                        continue
                    shared = values(config)
                    gain = sum(1 for prop, value in shared
                               if value is not None and value not in covered[prop])
                    if not gain:
                        continue
                    result = check(config)
                    if result is None:
                        continue
                    projected = {prop: usage[prop].copy() for prop in scored}
                    for prop, value in shared:
                        if value is not None:
                            projected[prop][value] += 1
                    imbalance = sum(
                        sum(projected[prop][value] ** 2 for value in universes[prop])
                        for prop in scored
                    )
                    score = (-gain, imbalance, rng.random())
                    if best_candidate is None or score < best_score:
                        best_key, best_candidate, best_score = key, (config, result, sig), score
            if best_candidate is None:
                break
            config, result, sig = best_candidate
            selected[best_key].append((config, result))
            chosen.add(sig)
            for prop, value in values(config):
                if value is not None:
                    usage[prop][value] += 1
                    covered[prop].add(value)

        for key in order:
            for config, result in selected[key]:
                emit(config, *result)
        return {k: set(vals) - covered.get(k, set()) for k, vals in must_values.items() if set(vals) - covered.get(k, set())}

    @staticmethod
    def _match_plan(model: m.ArticleModel, links: Mapping[str, str], warnings: list[str]) -> tuple[dict[str, str], bool]:
        """``({follower name: source name}, usable)`` for the Match rules that apply to this article.

        A rule whose follower the article does not offer simply does not apply. A follower whose source the article
        does not offer, or whose values share nothing with the source's, cannot be satisfied: the article is not
        generated and the reason is reported - it is never generated with an unmatched property."""
        by_key = {p.key: p for p in model.properties}
        offered = lambda p: {v.value for v in p.values if p.allowed_keys is None or v.key in p.allowed_keys}
        follow: dict[str, str] = {}
        usable = True
        for follower_key, source_key in links.items():
            follower = by_key.get(follower_key)
            if follower is None:
                continue
            source = by_key.get(source_key)
            if source is None or not source.values:
                warnings.append(f"{model.base_code}: {follower.name} cannot follow {source_key}: the article does not "
                                f"offer it. The article was not generated.")
                usable = False
                continue
            theirs, ours = offered(source), offered(follower)
            if not theirs & ours:
                warnings.append(f"{model.base_code}: no value of {follower.name} equals a value of {source.name}, so "
                                f"it cannot follow it. The article was not generated.")
                usable = False
                continue
            if theirs - ours:
                warnings.append(f"{model.base_code}: {follower.name} follows {source.name}; the value(s) "
                                f"{', '.join(sorted(theirs - ours))} of {source.name} are not offered by "
                                f"{follower.name}, so combinations using them are skipped.")
            follow[follower.name_upper] = source.name_upper
        return follow, usable

    def price_skus(self, skus: Sequence[GeneratedSku], *, currency: str, price_date: str,
                   reporter=None) -> list[GeneratedSku]:
        """Price an already-enumerated SKU list from this repository’s OCD price CSV table.

        The SKU list and its order are preserved. Currency/date changes never re-enumerate configurations.
        """
        if not skus:
            return []
        if not ymd(price_date):
            raise GenerationError("A price date is required.")
        currency = self.resolve_currency(currency)
        calculator = self._price_calculator()
        cache: dict[tuple, PriceResult] = {}
        priced_skus: list[GeneratedSku] = []
        for index, sku in enumerate(skus, 1):
            resolved = ResolvedConfiguration.of(sku.base_article, sku.varconds, dict(sku.pricing_factors))
            result = cache.get(resolved.price_key)
            if result is None:
                result = cache[resolved.price_key] = calculator.price_resolved(
                    resolved, price_date=price_date, currency=currency)
            priced_skus.append(self._with_price(sku, result))
            if reporter is not None and index % 500 == 0:
                reporter.note(f"Pricing {index:,}/{len(skus):,} SKU(s) in {currency}")
                reporter.advance(f"Priced {index:,}/{len(skus):,} SKU(s)")
        if reporter is not None and len(skus) % 500:
            reporter.advance(f"Priced {len(skus):,}/{len(skus):,} SKU(s)")
        return priced_skus

    def _with_price(self, sku: GeneratedSku, priced: PriceResult) -> GeneratedSku:
        message = ""
        if priced.total is None:
            reasons = [d.message for d in priced.diagnostics if d.severity is dg.Severity.ERROR]
            message = reasons[0] if reasons else "price could not be resolved"
        return dataclasses.replace(sku, price=priced.total, currency=priced.currency,
                                   status="ok" if priced.total is not None else "unpriced", message=message,
                                   price_components=self._price_components(priced))

    def _sku(self, index, article_number, series, label, final, variant, model, config, result,
             priced: PriceResult | None) -> GeneratedSku:
        message = ""
        if priced is not None and priced.total is None:
            reasons = [d.message for d in priced.diagnostics if d.severity is dg.Severity.ERROR]
            message = reasons[0] if reasons else "price could not be resolved"
        by_key = {a.prop.key: a for a in config.assignments}
        selected = [
            a for a in (by_key.get(p.key) for p in model.properties)
            if a is not None and a.value is not None and not a.hidden and a.prop.scope.upper() == "C"
        ]
        values = tuple((a.prop.class_name, a.prop.name, a.value.value, a.value.encoded) for a in selected)
        def english(labels, fallback):
            return next((text.strip() for language, text in labels
                         if str(language).casefold() in {"en", "en-us", "en-gb"} and str(text).strip()),
                        fallback)
        variant_text = " | ".join(
            f"{english(a.prop.labels, a.prop.name)}={english(a.value.labels, a.value.value)}"
            for a in selected
        )
        ordered = [(p, by_key.get(p.key)) for p in model.properties]
        visible = [(p, a) for p, a in ordered if a is not None and a.value is not None and not a.hidden]
        prop_textnr, value_textnr = self._text_numbers()
        features = tuple(
            SkuFeature(class_name=p.class_name, name=p.name, value=a.value.value, code=a.value.encoded,
                       configurable=p.scope.upper() == "C",
                       name_texts=self._complete(
                           self._labels("propertytext", prop_textnr.get((p.class_name, p.name), "")), p.name),
                       value_texts=self._complete(
                           self._labels("propvaluetext",
                                        value_textnr.get((p.class_name, p.name, a.value.value), "")),
                           a.value.value))
            for p, a in visible)
        prop_varcode = ";".join(
            f"{self._prop_token(p.name)}=@"
            + (self._prop_token(a.value.value) if a is not None and a.value is not None and not a.hidden
               and a.value.value else "VOID")
            for p, a in ordered
        )
        article = self.dataset.articles.get(article_number, {})
        return GeneratedSku(
            index=index, base_article=article_number, series_id=series, final_article=final,
            variant_code=variant, ofml_varcode=ofml_varcode(config.assignments, model),
            configuration_text=configuration_text(config.assignments), label=label, values=values, variant_text=variant_text,
            varconds=tuple(dict.fromkeys(x for x in result.varconds if x)),
            pricing_factors=tuple(result.pricing_factors.items()), scheme_id=model.scheme_id,
            price=priced.total if priced is not None else None,
            currency=priced.currency if priced is not None else "",
            status=("ok" if priced.total is not None else "unpriced") if priced is not None else "not priced",
            message=message,
            features=features, prop_varcode=prop_varcode,
            short_texts=self._labels("artshorttext", article.get("short_textnr", "")),
            long_texts=self._labels("artlongtext", article.get("long_textnr", ""), separator="\n"),
            order_unit=(article.get("order_unit") or "").strip(),
            pkg_name=self._ofml_package(article_number), package=self.package_info(),
            price_components=self._price_components(priced),
        )


__all__ = [
    "ArticleDescription", "GeneratedSku", "GenerationError", "PackageInfo", "SkuFeature", "SkuPriceComponent", "GenerationOutcome", "MAX_NODES", "MODE_DEFAULT",
    "MODE_FIXED", "MODE_MATCH", "MODE_SHARED", "MODE_VARY", "match_cycle", "OcdArticleGenerator", "PropertyChoice", "PropertyInfo", "PropertyRule", "RelationInfo", "ValueInfo",
    "configuration_text",
]
