"""Read English Text Master source records from configured OCD repositories.

The Article OBX Generator's repository discovery and OCD CSV reader are reused.
OCD stores attributes and options in shared property/propertyvalue tables; the
owning class is classified from explicit class tokens or its linked English
PropClassText description. Ambiguous and Misc classes are excluded.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable, Iterable

from core.config import AppConfig
from services.ocd_engine.catalogue import OcdCatalogueService
from services.ocd_engine.csv_loader import OcdCsvLoader
from services.ocd_engine.workspace_catalogue import WorkspaceCatalogueService
from data_centre.domains.text_master.models import TextCategory
from services.engineering import class_naming
from services.mdb_classification_service import MdbClassificationService
from data_centre.domains.text_master.scanning import TextSourceRecord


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


_ENGLISH_LANGUAGE_ORDER = ("en", "en-us", "en-gb", "en-uk")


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

    def __init__(self, config: AppConfig):
        self.config = config
        workspace_paths = list((getattr(config, "manufacturer_workspaces", {}) or {}).values())
        workspace_paths.extend(getattr(config, "repository_workspaces", None) or [])
        workspace_paths = list(dict.fromkeys(str(path) for path in workspace_paths if str(path or "").strip()))
        if workspace_paths:
            self.catalogue = WorkspaceCatalogueService("", workspace_paths)
        else:
            root = getattr(config, "metatype_repository_root", "") or ""
            self.catalogue = OcdCatalogueService(root)
        self.csv_loader = OcdCsvLoader()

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

        scan = self.catalogue.scan()
        groups = []
        seen = set()
        for program in scan.programs:
            rows = self.csv_loader.read_table(program.db_dir, "article")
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
        articles = self.csv_loader.read_table(group.db_dir, "article")
        article_ids = {
            str(row.get("article_nr") or "").strip()
            for row in articles
            if str(row.get("manufacturer") or "").strip() == group.manufacturer
            and str(row.get("series") or "").strip() == group.series_name
            and str(row.get("article_nr") or "").strip()
        }
        if not article_ids:
            return []

        classes = self.csv_loader.read_table(group.db_dir, "propertyclass")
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
        class_texts = _english_texts(self.csv_loader.read_table(group.db_dir, "propclasstext"))
        class_categories = {}
        for class_id in class_ids:
            kind = class_naming.class_kind(class_id)
            if kind == class_naming.ATTRIBUTE:
                category = "Attribute"
            elif kind == class_naming.OPTION:
                category = "Option"
            elif kind == class_naming.VISUAL:
                category = "Misc"
            else:
                name_suggestion = MdbClassificationService.suggest(class_id)
                if name_suggestion in {"Attribute", "Option"}:
                    category = name_suggestion
                else:
                    descriptions = {
                        MdbClassificationService.suggest_from_description(class_texts[text_id])
                        for text_id in class_text_ids_by_class.get(class_id, ())
                        if text_id in class_texts
                    }
                    # Conflicting class descriptions are not resolved by row order.
                    category = next(iter(descriptions)) if len(descriptions) == 1 else "Misc"
            class_categories[class_id] = category
        properties = self.csv_loader.read_table(group.db_dir, "property")
        property_pairs = {
            (
                str(row.get("prop_class") or "").strip(),
                str(row.get("property") or "").strip(),
            )
            for row in properties
            if str(row.get("prop_class") or "").strip() in class_ids
            and str(row.get("property") or "").strip()
        }
        property_text_ids_by_category = defaultdict(set)
        for row in properties:
            class_id = str(row.get("prop_class") or "").strip()
            key = (class_id, str(row.get("property") or "").strip())
            text_id = str(row.get("prop_textnr") or "").strip()
            if key in property_pairs and text_id:
                category = class_categories.get(class_id, "Misc")
                if category in {"Attribute", "Option"}:
                    property_text_ids_by_category[category].add(text_id)
        values = self.csv_loader.read_table(group.db_dir, "propertyvalue")
        value_text_ids_by_category = defaultdict(set)
        for row in values:
            class_id = str(row.get("prop_class") or "").strip()
            key = (class_id, str(row.get("property") or "").strip())
            text_id = str(row.get("pval_textnr") or "").strip()
            if key in property_pairs and text_id:
                category = class_categories.get(class_id, "Misc")
                if category in {"Attribute", "Option"}:
                    value_text_ids_by_category[category].add(text_id)

        property_texts = _english_texts(self.csv_loader.read_table(group.db_dir, "propertytext"))
        value_texts = _english_texts(self.csv_loader.read_table(group.db_dir, "propvaluetext"))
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
                        source_entity_id=text_id,
                        source_field="en",
                        manufacturer=group.manufacturer,
                        series_name=group.series_name,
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
                        source_entity_id=text_id,
                        source_field="en",
                        manufacturer=group.manufacturer,
                        series_name=group.series_name,
                    ))
        return records

    def load_records(
        self,
        groups: Iterable[OcdRepositorySeries],
        *,
        progress: Callable[[str, int, int], None] | None = None,
        cancel_event: Event | None = None,
    ) -> OcdSeriesLoadResult:
        """Load selected series independently; the caller decides whether to commit a batch scan."""
        selected = list(groups)
        records = []
        issues = []
        for index, group in enumerate(selected, start=1):
            if cancel_event is not None and cancel_event.is_set():
                return OcdSeriesLoadResult(tuple(records), tuple(issues), True, len(selected))
            try:
                records.extend(self._records_for_series(group))
            except Exception as error:
                issues.append(OcdSeriesLoadIssue(group.series_id, group.series_name, str(error)))
            finally:
                if progress is not None:
                    progress(group.series_name, index, len(selected))
        return OcdSeriesLoadResult(tuple(records), tuple(issues), False, len(selected))
