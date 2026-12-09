"""Read English Text Master source records from configured OCD repositories.

The Article OBX Generator's repository discovery and OCD CSV reader are reused.
OCD stores option/finish definitions in the same property/propertyvalue tables;
this loader deliberately does not guess which property classes are options.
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
    """Discover OCD series and extract only referenced English property text.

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
        class_ids = {
            str(row.get("prop_class") or "").strip()
            for row in classes
            if str(row.get("article_nr") or "").strip() in article_ids
            and str(row.get("prop_class") or "").strip()
        }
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
        property_text_ids = {
            str(row.get("prop_textnr") or "").strip()
            for row in properties
            if (
                str(row.get("prop_class") or "").strip(),
                str(row.get("property") or "").strip(),
            ) in property_pairs
            and str(row.get("prop_textnr") or "").strip()
        }
        values = self.csv_loader.read_table(group.db_dir, "propertyvalue")
        value_text_ids = {
            str(row.get("pval_textnr") or "").strip()
            for row in values
            if (
                str(row.get("prop_class") or "").strip(),
                str(row.get("property") or "").strip(),
            ) in property_pairs
            and str(row.get("pval_textnr") or "").strip()
        }

        property_texts = _english_texts(self.csv_loader.read_table(group.db_dir, "propertytext"))
        value_texts = _english_texts(self.csv_loader.read_table(group.db_dir, "propvaluetext"))
        records = []
        for text_id in sorted(property_text_ids):
            text = property_texts.get(text_id)
            if text:
                records.append(TextSourceRecord(
                    category=TextCategory.PROPERTY_NAME,
                    source_text=text,
                    source_system="OCD",
                    series_id=group.series_id,
                    source_entity_type="ocd_propertytext",
                    source_entity_id=text_id,
                    source_field="en",
                    manufacturer=group.manufacturer,
                    series_name=group.series_name,
                ))
        for text_id in sorted(value_text_ids):
            text = value_texts.get(text_id)
            if text:
                records.append(TextSourceRecord(
                    category=TextCategory.PROPERTY_VALUE,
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
