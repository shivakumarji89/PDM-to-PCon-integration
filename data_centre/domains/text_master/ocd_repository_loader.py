"""Read English Text Master source records from configured OCD repositories.

The Article OBX Generator's repository discovery and OCD CSV reader are reused.
OCD stores attributes and options in shared property/propertyvalue tables; the
owning class is classified from explicit class tokens or its linked English
PropClassText description. Ambiguous and Misc classes are excluded.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
from dataclasses import dataclass
from pathlib import Path
import re
from threading import Event
from typing import Callable, Iterable

from core.config import AppConfig
from services.ocd_engine.catalogue import OcdCatalogueService
from services.ocd_engine.csv_loader import OcdCsvLoader
from services.ocd_engine.workspace_catalogue import WorkspaceCatalogueService
from services.ocd_engine.schema_loader import load_schemas
from data_centre.domains.text_master.models import TextCategory
from services.engineering import class_naming
from services.mdb_classification_service import MdbClassificationService
from data_centre.domains.text_master.scanning import TextSourceRecord
from data_centre.domains.raw_inventory.models import RawOptionValueRecord


@dataclass(frozen=True)
class OcdRepositorySeries:
    """One manufacturer/program/series scope within an OCD repository."""

    series_id: str
    series_name: str
    manufacturer: str
    program: str
    db_dir: Path
    article_count: int

    @property
    def display_name(self) -> str:
        return f"{self.series_name} · {self.manufacturer} / {self.program}"


@dataclass(frozen=True)
class OcdSeriesLoadIssue:
    series_id: str
    series_name: str
    message: str


@dataclass(frozen=True)
class OcdSeriesLoadResult:
    records: tuple[TextSourceRecord, ...]
    issues: tuple[OcdSeriesLoadIssue, ...]
    cancelled: bool = False
    series_count: int = 0
    classifications: tuple["OcdClassClassification", ...] = ()
    classification_data_complete: bool = True
    raw_records: tuple[RawOptionValueRecord, ...] = ()


@dataclass(frozen=True)
class OcdClassClassification:
    manufacturer: str
    program: str
    series_id: str
    series_name: str
    class_id: str
    category: str
    descriptions: tuple[str, ...] = ()
    article_count: int = 0
    property_count: int = 0
    value_count: int = 0
    is_overridden: bool = False
    # Category from the automatic rules alone (ignores any saved override), so the
    # review dialog can offer "Automatic" and show what removing an override gives.
    automatic_category: str = ""


_ENGLISH_LANGUAGE_ORDER = ("en", "en-us", "en-gb", "en-uk")
_CLASS_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9]+")


def _class_category(class_id: str, descriptions: Iterable[str]) -> str:
    """Return Attribute, Option, Excluded, or Unclassified without guessing.

    Finish classes are Options even when a manufacturer-specific class ID also
    contains an Attribute token. Short/Long Text and visual classes stay excluded.
    """
    name_tokens = {
        token.casefold()
        for token in _CLASS_TOKEN_SPLIT.split(str(class_id or ""))
        if token
    }
    description_values = [
        str(value or "").strip()
        for value in descriptions
        if str(value or "").strip()
    ]
    description_tokens = [
        {
            token.casefold()
            for token in _CLASS_TOKEN_SPLIT.split(value)
            if token
        }
        for value in description_values
    ]

    def is_text_control(tokens: set[str]) -> bool:
        return (
            {"short", "text"} <= tokens
            or {"long", "text"} <= tokens
            or "shorttext" in tokens
            or "longtext" in tokens
        )

    if is_text_control(name_tokens) or any(
        is_text_control(tokens) for tokens in description_tokens
    ):
        return "Excluded"

    kind = class_naming.class_kind(class_id)
    if kind == class_naming.VISUAL:
        return "Excluded"

    description_suggestions = set()
    for description in description_values:
        suggestion = MdbClassificationService.suggest_from_description(description)
        if suggestion in {"Attribute", "Option"}:
            description_suggestions.add(suggestion)
        tokens = {
            token.casefold()
            for token in _CLASS_TOKEN_SPLIT.split(description)
            if token
        }
        if tokens & {"misc", "miscellaneous", "visual", "graphic"}:
            description_suggestions.add("Excluded")

    finish_tokens = {"finish", "finishes", "finishing"}
    is_finish = bool(
        name_tokens & finish_tokens
        or any(tokens & finish_tokens for tokens in description_tokens)
    )
    if is_finish:
        return (
            "Option"
            if not description_suggestions or description_suggestions <= {"Option"}
            else "Unclassified"
        )

    if kind == class_naming.ATTRIBUTE:
        return "Attribute"
    if kind == class_naming.OPTION:
        return "Option"

    name_suggestion = MdbClassificationService.suggest(class_id)
    if name_suggestion in {"Attribute", "Option"}:
        return name_suggestion

    if len(description_suggestions) == 1:
        return next(iter(description_suggestions))
    return "Unclassified"

def _english_texts(rows) -> dict[str, str]:
    """Join ordered text lines for English variants only; never fall back to another language."""
    grouped: dict[str, dict[str, list[tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        text_id = str(row.get("textnr") or "").strip()
        language = str(row.get("language") or "").strip().lower().replace("_", "-")
        if not text_id or language not in _ENGLISH_LANGUAGE_ORDER:
            continue
        try:
            line_number = int(str(row.get("line_nr") or "0").strip() or 0)
        except ValueError:
            line_number = 0
        text = str(row.get("text") or "").strip()
        if text:
            grouped[text_id][language].append((line_number, text))

    result = {}
    for text_id, languages in grouped.items():
        language = next((item for item in _ENGLISH_LANGUAGE_ORDER if item in languages), None)
        if language is None:
            continue
        result[text_id] = " ".join(
            text for _, text in sorted(languages[language], key=lambda item: item[0]) if text
        ).strip()
    return {key: value for key, value in result.items() if value}


class OcdRepositoryTextSourceLoader:
    """Discover OCD series and extract only referenced English property and option text.

    No active Workbench Snapshot, PDM connection, or source-file write is used.
    """

    def __init__(self, config: AppConfig, class_overrides: dict | None = None):
        self.config = config
        self.class_overrides = dict(class_overrides or {})
        self._table_cache = {}
        workspace_paths = list((getattr(config, "manufacturer_workspaces", {}) or {}).values())
        workspace_paths.extend(getattr(config, "repository_workspaces", None) or [])
        workspace_paths = list(dict.fromkeys(str(path) for path in workspace_paths if str(path or "").strip()))
        if workspace_paths:
            self.catalogue = WorkspaceCatalogueService("", workspace_paths)
        else:
            root = getattr(config, "metatype_repository_root", "") or ""
            self.catalogue = OcdCatalogueService(root)
        self.csv_loader = OcdCsvLoader()

    def _read_table(self, db_dir: Path, table_name: str):
        key = (str(Path(db_dir).resolve()), table_name)
        if key not in self._table_cache:
            self._table_cache[key] = self.csv_loader.read_table(db_dir, table_name)
        return self._table_cache[key]

    def _override_for(self, group: OcdRepositorySeries, class_id: str) -> str | None:
        return self.class_overrides.get(
            (group.manufacturer, group.program, class_id)
        ) or self.class_overrides.get(
            f"{group.manufacturer}|{group.program}|{class_id}"
        )

    def list_series(self, *, force_refresh: bool = False) -> list[OcdRepositorySeries]:
        """Return the available manufacturer/program/series scopes from OCD article tables."""
        if force_refresh:
            # Recreate the reader so its in-memory file and catalogue caches are discarded.
            paths = list((getattr(self.config, "manufacturer_workspaces", {}) or {}).values())
            paths.extend(getattr(self.config, "repository_workspaces", None) or [])
            paths = list(dict.fromkeys(str(path) for path in paths if str(path or "").strip()))
            self.catalogue = (
                WorkspaceCatalogueService("", paths)
                if paths else OcdCatalogueService(getattr(self.config, "metatype_repository_root", "") or "")
            )
            self._table_cache.clear()

        scan = self.catalogue.scan()
        groups = []
        seen = set()
        for program in scan.programs:
            rows = self._read_table(program.db_dir, "article")
            counts = defaultdict(int)
            for row in rows:
                if str(row.get("manufacturer") or "").strip() != program.manufacturer_id:
                    continue
                series = str(row.get("series") or "").strip()
                article = str(row.get("article_nr") or "").strip()
                if series and article:
                    counts[series] += 1
            for series, article_count in sorted(counts.items(), key=lambda item: item[0].casefold()):
                stable_id = f"{program.manufacturer_id}:{program.program}:{series}"
                if stable_id in seen:
                    continue
                seen.add(stable_id)
                groups.append(OcdRepositorySeries(
                    series_id=stable_id,
                    series_name=series,
                    manufacturer=program.manufacturer_id,
                    program=program.program,
                    db_dir=program.db_dir,
                    article_count=article_count,
                ))
        return sorted(groups, key=lambda item: (
            item.manufacturer.casefold(), item.series_name.casefold(), item.program.casefold()
        ))

    def _records_for_series(self, group: OcdRepositorySeries) -> list[TextSourceRecord]:
        """Join series articles → classes → properties/values → English text IDs."""
        articles = self._read_table(group.db_dir, "article")
        article_ids = {
            str(row.get("article_nr") or "").strip()
            for row in articles
            if str(row.get("manufacturer") or "").strip() == group.manufacturer
            and str(row.get("series") or "").strip() == group.series_name
            and str(row.get("article_nr") or "").strip()
        }
        if not article_ids:
            return []

        classes = self._read_table(group.db_dir, "propertyclass")
        selected_classes = [
            row for row in classes
            if str(row.get("article_nr") or "").strip() in article_ids
            and str(row.get("prop_class") or "").strip()
        ]
        class_ids = {str(row.get("prop_class") or "").strip() for row in selected_classes}
        class_text_ids_by_class = defaultdict(set)
        for row in selected_classes:
            class_id = str(row.get("prop_class") or "").strip()
            text_id = str(row.get("textnr") or "").strip()
            if class_id and text_id:
                class_text_ids_by_class[class_id].add(text_id)
        # PropClassText is optional: standard class IDs can still be classified
        # without it; unknown classes remain Unclassified and are not imported.
        class_texts = _english_texts(self._read_table(group.db_dir, "propclasstext"))
        class_categories = {}
        for class_id in class_ids:
            descriptions = [
                class_texts[text_id]
                for text_id in sorted(class_text_ids_by_class.get(class_id, ()))
                if text_id in class_texts
            ]
            class_categories[class_id] = (
                self._override_for(group, class_id)
                or _class_category(class_id, descriptions)
            )
        properties = self._read_table(group.db_dir, "property")
        property_pairs = {
            (
                str(row.get("prop_class") or "").strip(),
                str(row.get("property") or "").strip(),
            )
            for row in properties
            if str(row.get("prop_class") or "").strip() in class_ids
            and str(row.get("property") or "").strip()
        }
        article_ids_by_class = defaultdict(set)
        for class_row in selected_classes:
            class_id = str(class_row.get("prop_class") or "").strip()
            article_id = str(class_row.get("article_nr") or "").strip()
            if class_id and article_id:
                article_ids_by_class[class_id].add(article_id)

        property_text_ids_by_category = defaultdict(set)
        source_context_by_text = defaultdict(list)
        for row in properties:
            class_id = str(row.get("prop_class") or "").strip()
            key = (class_id, str(row.get("property") or "").strip())
            text_id = str(row.get("prop_textnr") or "").strip()
            if key in property_pairs and text_id:
                category = class_categories.get(class_id, "Misc")
                if category in {"Attribute", "Option"}:
                    property_text_ids_by_category[category].add(text_id)
                    for article_id in sorted(article_ids_by_class.get(class_id, ())):
                        source_context_by_text[("property", category, text_id)].append({
                            "program": group.program, "article_nr": article_id,
                            "prop_class": class_id, "property_id": key[1],
                            "textnr": text_id,
                        })
        values = self._read_table(group.db_dir, "propertyvalue")
        value_text_ids_by_category = defaultdict(set)
        for row in values:
            class_id = str(row.get("prop_class") or "").strip()
            key = (class_id, str(row.get("property") or "").strip())
            text_id = str(row.get("pval_textnr") or "").strip()
            if key in property_pairs and text_id:
                category = class_categories.get(class_id, "Misc")
                if category in {"Attribute", "Option"}:
                    value_text_ids_by_category[category].add(text_id)
                    for article_id in sorted(article_ids_by_class.get(class_id, ())):
                        source_context_by_text[("value", category, text_id)].append({
                            "program": group.program, "article_nr": article_id,
                            "prop_class": class_id, "property_id": key[1],
                            "textnr": text_id,
                        })

        def source_context(kind, class_category, text_id):
            references = {
                (
                    item.get("program", ""), item.get("article_nr", ""),
                    item.get("prop_class", ""), item.get("property_id", ""),
                    item.get("textnr", ""),
                )
                for item in source_context_by_text[(kind, class_category, text_id)]
            }
            return {"references": [
                {
                    "program": program, "article_nr": article_id,
                    "prop_class": class_id, "property_id": property_id,
                    "textnr": text_id,
                }
                for program, article_id, class_id, property_id, text_id in sorted(references)
            ]}

        property_texts = _english_texts(self._read_table(group.db_dir, "propertytext"))
        value_texts = _english_texts(self._read_table(group.db_dir, "propvaluetext"))
        records = []
        for class_category, text_category in (
            ("Attribute", TextCategory.PROPERTY_NAME),
            ("Option", TextCategory.OPTION_NAME),
        ):
            for text_id in sorted(property_text_ids_by_category[class_category]):
                text = property_texts.get(text_id)
                if text:
                    records.append(TextSourceRecord(
                        category=text_category,
                        source_text=text,
                        source_system="OCD",
                        series_id=group.series_id,
                        source_entity_type="ocd_propertytext",
                        source_entity_id=f"{text_category.value}:{text_id}",
                        source_field="en",
                        manufacturer=group.manufacturer,
                        series_name=group.series_name,
                        source_context=source_context("property", class_category, text_id),
                    ))
        for class_category, text_category in (
            ("Attribute", TextCategory.PROPERTY_VALUE),
            ("Option", TextCategory.OPTION_VALUE),
        ):
            for text_id in sorted(value_text_ids_by_category[class_category]):
                text = value_texts.get(text_id)
                if text:
                    records.append(TextSourceRecord(
                        category=text_category,
                        source_text=text,
                        source_system="OCD",
                        series_id=group.series_id,
                        source_entity_type="ocd_propvaluetext",
                        source_entity_id=f"{text_category.value}:{text_id}",
                        source_field="en",
                        manufacturer=group.manufacturer,
                        series_name=group.series_name,
                        source_context=source_context("value", class_category, text_id),
                    ))
        return records

    def _raw_option_value_records_for_series(self, group: OcdRepositorySeries) -> list[RawOptionValueRecord]:
        """Extract one raw row per article/class/property/value source occurrence.

        OCD's propertyvalue table has no standalone value ID. Its stable source
        identity is therefore derived from the source path and the complete
        article/class/property/value-row identity, not from display text.
        """
        articles = self._read_table(group.db_dir, "article")
        article_ids = {
            str(row.get("article_nr") or "").strip()
            for row in articles
            if str(row.get("manufacturer") or "").strip() == group.manufacturer
            and str(row.get("series") or "").strip() == group.series_name
            and str(row.get("article_nr") or "").strip()
        }
        if not article_ids:
            return []

        selected_classes = [
            row for row in self._read_table(group.db_dir, "propertyclass")
            if str(row.get("article_nr") or "").strip() in article_ids
            and str(row.get("prop_class") or "").strip()
        ]
        articles_by_class = defaultdict(set)
        for row in selected_classes:
            articles_by_class[str(row.get("prop_class") or "").strip()].add(
                str(row.get("article_nr") or "").strip()
            )

        class_text_ids = defaultdict(set)
        for row in selected_classes:
            class_id = str(row.get("prop_class") or "").strip()
            text_id = str(row.get("textnr") or "").strip()
            if class_id and text_id:
                class_text_ids[class_id].add(text_id)
        class_texts = _english_texts(self._read_table(group.db_dir, "propclasstext"))
        categories = {}
        for class_id in articles_by_class:
            descriptions = [
                class_texts[text_id]
                for text_id in sorted(class_text_ids[class_id])
                if text_id in class_texts
            ]
            categories[class_id] = (
                self._override_for(group, class_id)
                or _class_category(class_id, descriptions)
            )

        property_rows = self._read_table(group.db_dir, "property")
        property_texts = _english_texts(self._read_table(group.db_dir, "propertytext"))
        value_rows = self._read_table(group.db_dir, "propertyvalue")
        value_texts = _english_texts(self._read_table(group.db_dir, "propvaluetext"))
        source_path = str(group.db_dir.resolve())
        records = []
        for prop in property_rows:
            class_id = str(prop.get("prop_class") or "").strip()
            property_id = str(prop.get("property") or "").strip()
            if not class_id or not property_id or categories.get(class_id) != "Option":
                continue
            property_text_id = str(prop.get("prop_textnr") or "").strip()
            property_name = property_texts.get(property_text_id, "")
            if not property_name:
                continue
            matching_values = [
                value for value in value_rows
                if str(value.get("prop_class") or "").strip() == class_id
                and str(value.get("property") or "").strip() == property_id
            ]
            for article_id in sorted(articles_by_class.get(class_id, ())):
                for value in matching_values:
                    value_text_id = str(value.get("pval_textnr") or "").strip()
                    value_text = value_texts.get(value_text_id, "")
                    if not value_text:
                        continue
                    position = str(value.get("pos_pval") or "").strip()
                    value_from = str(value.get("value_from") or "").strip()
                    value_to = str(value.get("value_to") or "").strip()
                    relation_id = str(value.get("rel_obj") or "").strip()
                    identity = (
                        "OCD", group.manufacturer, group.program, group.series_id,
                        article_id, class_id, property_id, position, value_text_id,
                        value_from, value_to, relation_id,
                    )
                    source_key = hashlib.sha256(
                        "\\x1f".join(identity).encode("utf-8")
                    ).hexdigest()
                    records.append(RawOptionValueRecord(
                        source_key=source_key,
                        source_system="OCD",
                        manufacturer=group.manufacturer,
                        program=group.program,
                        series_id=group.series_id,
                        series_name=group.series_name,
                        article_nr=article_id,
                        property_class_id=class_id,
                        property_id=property_id,
                        property_text_id=property_text_id,
                        property_name=property_name,
                        option_id=property_id,
                        option_text_id=property_text_id,
                        option_name=property_name,
                        option_value_id=":".join((position, value_from, value_to, relation_id)),
                        option_value_text_id=value_text_id,
                        option_value=value_text,
                        source_path=source_path,
                    ))
        return records

    def _validate_required_tables(self, group: OcdRepositorySeries):
        schemas = load_schemas(group.db_dir)
        required = ("article", "propertyclass", "property", "propertyvalue", "propertytext", "propvaluetext")
        missing = [
            name for name in required
            if name not in schemas or not (group.db_dir / schemas[name].file).is_file()
        ]
        if missing:
            raise ValueError(
                "Required OCD source table file(s) are missing: " + ", ".join(missing)
            )

    def _classification_report_for_series(self, group: OcdRepositorySeries):
        articles = self._read_table(group.db_dir, "article")
        article_ids = {
            str(row.get("article_nr") or "").strip()
            for row in articles
            if str(row.get("manufacturer") or "").strip() == group.manufacturer
            and str(row.get("series") or "").strip() == group.series_name
            and str(row.get("article_nr") or "").strip()
        }
        selected_classes = [
            row for row in self._read_table(group.db_dir, "propertyclass")
            if str(row.get("article_nr") or "").strip() in article_ids
            and str(row.get("prop_class") or "").strip()
        ]
        articles_by_class = defaultdict(set)
        text_ids_by_class = defaultdict(set)
        for row in selected_classes:
            class_id = str(row.get("prop_class") or "").strip()
            article_id = str(row.get("article_nr") or "").strip()
            text_id = str(row.get("textnr") or "").strip()
            if article_id:
                articles_by_class[class_id].add(article_id)
            if text_id:
                text_ids_by_class[class_id].add(text_id)
        class_texts = _english_texts(self._read_table(group.db_dir, "propclasstext"))
        descriptions_complete = all(
            text_id in class_texts
            for text_ids in text_ids_by_class.values()
            for text_id in text_ids
        )
        property_counts = defaultdict(int)
        for row in self._read_table(group.db_dir, "property"):
            property_counts[str(row.get("prop_class") or "").strip()] += 1
        value_counts = defaultdict(int)
        for row in self._read_table(group.db_dir, "propertyvalue"):
            value_counts[str(row.get("prop_class") or "").strip()] += 1
        result = []
        for class_id in sorted(articles_by_class):
            descriptions = tuple(sorted({
                class_texts[text_id] for text_id in text_ids_by_class[class_id]
                if text_id in class_texts
            }))
            override = self._override_for(group, class_id)
            automatic = _class_category(class_id, descriptions)
            result.append(OcdClassClassification(
                manufacturer=group.manufacturer,
                program=group.program,
                series_id=group.series_id,
                series_name=group.series_name,
                class_id=class_id,
                category=override or automatic,
                descriptions=descriptions,
                article_count=len(articles_by_class[class_id]),
                property_count=property_counts[class_id],
                value_count=value_counts[class_id],
                is_overridden=override is not None,
                automatic_category=automatic,
            ))
        return result, descriptions_complete

    def load_records(
        self,
        groups: Iterable[OcdRepositorySeries],
        *,
        progress: Callable[[str, int, int], None] | None = None,
        cancel_event: Event | None = None,
    ) -> OcdSeriesLoadResult:
        """Load selected series independently; the caller decides whether to commit a batch scan."""
        selected = sorted(
            list(groups),
            key=lambda item: (str(item.db_dir).casefold(), item.series_name.casefold()),
        )
        records = []
        raw_records = []
        issues = []
        classifications = []
        classification_data_complete = True
        active_db_dir = None
        for index, group in enumerate(selected, start=1):
            current_db_dir = str(group.db_dir.resolve())
            if current_db_dir != active_db_dir:
                # Keep only one program's parsed tables in memory at a time.
                self._table_cache.clear()
                active_db_dir = current_db_dir
            if cancel_event is not None and cancel_event.is_set():
                return OcdSeriesLoadResult(tuple(records), tuple(issues), True, len(selected))
            try:
                self._validate_required_tables(group)
                schemas = load_schemas(group.db_dir)
                class_text_schema = schemas.get("propclasstext")
                if (
                    class_text_schema is None
                    or not (group.db_dir / class_text_schema.file).is_file()
                ):
                    classification_data_complete = False
                records.extend(self._records_for_series(group))
                raw_records.extend(self._raw_option_value_records_for_series(group))
                class_report, descriptions_complete = self._classification_report_for_series(group)
                classifications.extend(class_report)
                classification_data_complete = classification_data_complete and descriptions_complete
            except Exception as error:
                issues.append(OcdSeriesLoadIssue(group.series_id, group.series_name, str(error)))
            finally:
                if progress is not None:
                    progress(group.series_name, index, len(selected))
        return OcdSeriesLoadResult(
            tuple(records), tuple(issues), False, len(selected), tuple(classifications),
            classification_data_complete, tuple(raw_records),
        )
