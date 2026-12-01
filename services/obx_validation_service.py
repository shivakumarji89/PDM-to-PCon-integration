"""OBX Validation service.

Parses incoming OBX files independently from the CET SIF workflow.
OBX parsing is format-specific; PDM pricing is reused through the existing
shared pricing implementation until OBX-specific mapping is added.
"""
from __future__ import annotations

import math
from pathlib import Path
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from services.base_service import BaseService
from services.sif_validation_service import SifOption, SifResult, SifValidationService


@dataclass
class ObxLine:
    """One configured purchasable article extracted from an OBX file."""

    seq: int
    base_article: str
    final_article: str
    features: dict[str, str] = field(default_factory=dict)
    currency: str = ""
    obx_price: float = 0.0
    qty: int = 1
    plc: str = ""
    source_date: str = ""
    # Zero-based position of the source bskArticle in the parsed OBX file.
    # It lets filtered validation exports recover the original article XML
    # without keeping a second copy of the complete source document in memory.
    source_index: int = -1

    @property
    def _final_tokens(self) -> list[str]:
        return self.final_article.strip().split()

    @property
    def base(self) -> str:
        tokens = self._final_tokens
        return tokens[0] if tokens else self.base_article

    @property
    def pl(self) -> float:
        return self.obx_price

    @property
    def sp(self) -> float:
        return self.obx_price

    @property
    def options(self) -> list[SifOption]:
        return [SifOption(code=code) for code in self._final_tokens[1:]]

    @property
    def sif_price(self) -> float:
        return self.obx_price


@dataclass
class DuplicateOccurrence:
    """One original source row belonging to a duplicate group."""

    seq: int
    source_file: str
    source_path: str
    base_article: str
    final_article: str
    currency: str
    obx_price: float
    plc: str = ""
    source_date: str = ""


@dataclass
class DuplicateGroup:
    """All source rows sharing one currency + normalised final article."""

    currency: str
    base_article: str
    final_article: str
    occurrences: list[DuplicateOccurrence]
    source_files: list[str]
    source_paths: list[str]
    price_consistency: str  # "SAME" or "DIFFERENT"

    @property
    def occurrence_count(self) -> int:
        return len(self.occurrences)


@dataclass
class DuplicateReport:
    """Diagnostic breakdown of duplicate OBX source rows (not validation)."""

    total_rows: int = 0
    unique_rows: int = 0
    duplicate_rows: int = 0
    duplicate_groups: list[DuplicateGroup] = field(default_factory=list)


class ObxValidationService(BaseService):
    """Validate incoming OBX prices against PDM using shared pricing logic."""

    DUPLICATE_CSV_HEADER = [
        "Duplicate Group", "Currency", "Base Article", "Final Article",
        "Occurrence", "Source File", "Source Path", "Source Row", "OBX Price",
        "PLC", "Source Date", "Occurrence Count", "Price Consistency",
    ]

    _CALIBRATION_SAMPLE = 10

    @staticmethod
    def _local_name(element: ET.Element) -> str:
        return element.tag.rsplit("}", 1)[-1]

    @classmethod
    def _children(cls, element: ET.Element, name: str):
        return [child for child in list(element) if cls._local_name(child) == name]

    @staticmethod
    def _text(element: ET.Element | None) -> str:
        return (element.text or "").strip() if element is not None else ""

    @classmethod
    def _article_value(cls, article: ET.Element, article_type: str) -> str:
        for element in cls._children(article, "artNr"):
            if element.get("type", "").lower() == article_type.lower():
                return cls._text(element)
        return ""

    @classmethod
    def _features(cls, article: ET.Element) -> dict[str, str]:
        """Read features from the complete article subtree.

        OBX exports can nest feature elements below the bskArticle element.
        Keep feature extraction recursive (as the original OBX parser was),
        while price extraction remains direct-child-only so a parent article
        cannot inherit a nested child's price.
        """
        values: dict[str, str] = {}
        for feature in article.iter():
            if feature is article or cls._local_name(feature) != "feature":
                continue
            name = (feature.get("name") or "").strip()
            value = (feature.get("value") or "").strip()
            if name and value:
                values[name] = value
        return values

    @classmethod
    def _sale_price(cls, article: ET.Element) -> tuple[str, float]:
        prices = cls._children(article, "itemPrice")
        price = next((candidate for candidate in prices
                      if (candidate.get("type") or "").strip().lower() == "sale"
                      and (candidate.get("pd") or "").strip() == "1"), None)
        if price is None:
            return "", 0.0
        currency = (price.get("currency") or "").strip()
        try:
            value = float((price.get("value") or "0").replace(",", "."))
            if not math.isfinite(value):
                value = 0.0
        except (TypeError, ValueError):
            value = 0.0
        return currency, value

    @classmethod
    def _price_date(cls, article: ET.Element) -> str:
        dates = cls._children(article, "priceDate")
        return (dates[0].get("value") or "").strip() if dates else ""

    @classmethod
    def _completed_articles(cls, text: str) -> tuple[list[ET.Element], bool]:
        """Return completed OBX articles, recovering them from a truncated file.

        CET/pCon can leave an OBX document incomplete at the end of a large
        export. A strict ET.fromstring rejects the whole document in that
        case even though earlier bskArticle elements are complete and
        usable. XMLPullParser lets us retain those completed elements while
        discarding only the unfinished tail.
        """
        try:
            root = ET.fromstring(text)
            return [
                element for element in root.iter()
                if cls._local_name(element) == "bskArticle"
            ], False
        except ET.ParseError as original_error:
            # Recovery is intended for a truncated export, not arbitrary XML
            # corruption. Only EOF-style parser errors are eligible for tail
            # recovery; structural errors in the middle of the document remain
            # hard failures.
            error_text = str(original_error).lower()
            if "no element found" not in error_text and "unclosed token" not in error_text:
                raise

            parser = ET.XMLPullParser(events=("end",))
            try:
                parser.feed(text)
                parser.close()
            except ET.ParseError:
                pass

            articles: list[ET.Element] = []
            try:
                for _, element in parser.read_events():
                    if cls._local_name(element) == "bskArticle":
                        articles.append(element)
            except ET.ParseError:
                # XMLPullParser may surface the same malformed tail while
                # draining events. Events already collected remain valid.
                pass

            if not articles:
                raise original_error
            return articles, True

    def parse_obx(self, text: str) -> tuple[str, list[ObxLine]]:
        articles, recovered = self._completed_articles(text)
        lines: list[ObxLine] = []
        file_currency = ""
        skipped = 0

        for source_index, article in enumerate(articles):
            item_type = (article.get("itemType") or "").strip().lower()
            if item_type not in {"basketarticle", "basketaggregate"}:
                continue
            base_article = self._article_value(article, "base")
            final_article = self._article_value(article, "final")
            if not final_article:
                skipped += 1
                continue
            features = self._features(article)
            plc = features.pop("PLC", "")
            currency, obx_price = self._sale_price(article)
            source_date = self._price_date(article)
            if currency and not file_currency:
                file_currency = currency
            lines.append(
                ObxLine(
                    seq=len(lines) + 1,
                    base_article=base_article,
                    final_article=final_article,
                    features=features,
                    currency=currency,
                    obx_price=obx_price,
                    qty=1,
                    plc=plc,
                    source_date=source_date,
                    source_index=source_index,
                )
            )
        self.last_parse_skipped_count = skipped
        self.last_parse_recovered = recovered
        return file_currency, lines

    @staticmethod
    def _duplicate_key(line: ObxLine) -> tuple[str, str]:
        """Identify an OBX duplicate by article number and currency."""
        return (
            (line.currency or "").strip().upper(),
            " ".join(line.final_article.strip().upper().split()),
        )

    @classmethod
    def duplicate_count(cls, lines: list[ObxLine]) -> int:
        """Return extra source rows sharing the same article and currency.

        The same article in EUR and GBP is not a duplicate because those are
        separate currency-specific validations.
        """
        seen: set[tuple[str, str]] = set()
        duplicates = 0
        for line in lines:
            key = cls._duplicate_key(line)
            if key in seen:
                duplicates += 1
            else:
                seen.add(key)
        return duplicates

    def build_duplicate_report(
        self,
        lines: list[ObxLine],
        file_of_seq: dict[int, str] | None = None,
        paths: list[str] | None = None,
    ) -> DuplicateReport:
        """Explain where duplicate OBX rows came from (diagnostic only).

        Operates purely on already-loaded lines and source mappings; it never
        touches PDM, workers, SQL or validation. Grouping reuses
        ``_deduplicate`` so the duplicate definition (currency + normalised
        final article) is identical to validation and ``duplicate_count``.
        Files are identified by full path, so equal filenames in different
        folders stay distinct.
        """
        file_of_seq = file_of_seq or {}
        default_path = paths[0] if paths and len(paths) == 1 else ""
        unique, groups = self._deduplicate(lines)
        report = DuplicateReport(
            total_rows=len(lines),
            unique_rows=len(unique),
            duplicate_rows=len(lines) - len(unique),
        )
        for key, members in groups.items():
            if len(members) < 2:
                continue
            occurrences = []
            for line in members:
                path = file_of_seq.get(line.seq, default_path)
                occurrences.append(DuplicateOccurrence(
                    seq=line.seq,
                    source_file=Path(path).name if path else "",
                    source_path=path,
                    base_article=line.base_article,
                    final_article=line.final_article,
                    currency=line.currency,
                    obx_price=line.obx_price,
                    plc=line.plc,
                    source_date=line.source_date,
                ))
            prices = [o.obx_price for o in occurrences]
            consistency = "SAME" if max(prices) - min(prices) <= 0.005 else "DIFFERENT"
            source_paths = list(dict.fromkeys(o.source_path for o in occurrences))
            first = members[0]
            report.duplicate_groups.append(DuplicateGroup(
                currency=key[0],
                base_article=first.base_article,
                final_article=first.final_article,
                occurrences=occurrences,
                source_files=list(dict.fromkeys(o.source_file for o in occurrences)),
                source_paths=source_paths,
                price_consistency=consistency,
            ))
        return report

    def duplicate_report_csv_rows(self, report: DuplicateReport) -> list[list]:
        """One CSV row per original occurrence, preceded by the header."""
        rows: list[list] = [list(self.DUPLICATE_CSV_HEADER)]
        for index, group in enumerate(report.duplicate_groups, start=1):
            for number, occ in enumerate(group.occurrences, start=1):
                rows.append([
                    index, group.currency, occ.base_article, occ.final_article,
                    number, occ.source_file, occ.source_path, occ.seq,
                    occ.obx_price, occ.plc, occ.source_date,
                    group.occurrence_count, group.price_consistency,
                ])
        return rows

    def export_duplicate_report_csv(self, report: DuplicateReport, path: str | Path) -> int:
        """Write the report to CSV; returns the number of occurrence rows."""
        import csv

        rows = self.duplicate_report_csv_rows(report)
        with open(path, "w", newline="", encoding="utf-8-sig") as handle:
            csv.writer(handle).writerows(rows)
        return len(rows) - 1

    def _pricing_service(self, operation_control=None) -> SifValidationService:
        if operation_control is None:
            return self.context.sif_validation_service
        from services.cancellable_sif_validation_service import CancellableSifValidationService
        return CancellableSifValidationService(self.context, self._lookup_cache())

    @staticmethod
    def _candidate_sites(currency: str, repo, conn) -> list[int]:
        rows = repo._execute(
            "SELECT SiteId FROM Site WHERE UPPER(DomCurrCode) = UPPER(?) ORDER BY SiteId",
            (currency,),
            conn,
        )
        return [int(r.SiteId) for r in rows]

    def _resolve_site(self, currency, lines, pricing, repo, conn, calibration_date) -> int | None:
        return pricing.site_for_currency(currency, repo, conn, obx=True)

    @staticmethod
    def _validation_key(line: ObxLine) -> tuple[str, str]:
        """Identify one PDM pricing calculation by currency and article."""
        return ObxValidationService._duplicate_key(line)

    @staticmethod
    def _result_for_line(result: SifResult, line: ObxLine) -> SifResult:
        """Fan one PDM result back to a duplicate OBX source line."""
        status = result.status
        message = result.message
        if result.pdm_price is not None:
            if abs(line.sif_price - result.pdm_price) <= 0.005:
                status = "ok"
                message = ""
            else:
                status = "price_mismatch"
                message = (
                    f"price mismatch: OBX [{line.sif_price:.2f}] does NOT match "
                    f"PDM [{result.pdm_price:.2f}]"
                )
        return SifResult(
            seq=line.seq,
            sku=result.sku,
            currency=line.currency,
            plc=line.plc,
            qty=line.qty,
            source_date=line.source_date,
            sif_price=line.sif_price,
            pdm_price=result.pdm_price,
            status=status,
            message=message,
        )

    def _deduplicate(self, lines: list[ObxLine]) -> tuple[list[ObxLine], dict[tuple[str, str], list[ObxLine]]]:
        groups: dict[tuple[str, str], list[ObxLine]] = {}
        unique: list[ObxLine] = []
        for line in lines:
            key = self._validation_key(line)
            if key not in groups:
                groups[key] = []
                unique.append(line)
            groups[key].append(line)
        return unique, groups

    def dispatch_plan(
        self, lines: list[ObxLine]
    ) -> tuple[list[ObxLine], dict[int, list[ObxLine]]]:
        """Split source lines into unique validation lines before worker dispatch.

        Uses the same currency + normalised final article key as
        ``_deduplicate``. Returns the unique lines (first source occurrence of
        each key) and, per unique line ``seq``, every source line it stands for.
        """
        unique, groups = self._deduplicate(lines)
        return unique, {line.seq: groups[self._validation_key(line)] for line in unique}

    def expand_unique_result(
        self, result: SifResult, groups_by_seq: dict[int, list[ObxLine]]
    ) -> list[SifResult]:
        """Fan one unique result back to every source line it represents."""
        group = groups_by_seq.get(result.seq)
        if not group:
            return [result]
        return [self._result_for_line(result, line) for line in group]

    def expand_pending(
        self,
        remaining: list[ObxLine],
        source_lines: list[ObxLine],
        completed_seqs: set,
    ) -> list[ObxLine]:
        """Return the not-yet-completed source lines behind unique ``remaining``."""
        keys = {self._validation_key(line) for line in remaining}
        return [
            line for line in source_lines
            if line.seq not in completed_seqs and self._validation_key(line) in keys
        ]

    @staticmethod
    def _filtered_obx_document(source_path: str, selected_lines: list[ObxLine]) -> str:
        """Build a valid OBX containing only the selected source articles.

        The source document is parsed again only when an export is requested,
        so normal validation does not retain large XML strings in memory.
        Selected bskArticle elements are copied from the original source;
        their original attributes and article content are therefore preserved.
        """
        text = Path(source_path).read_text(encoding="utf-8", errors="ignore")
        articles, _recovered = ObxValidationService._completed_articles(text)
        selected_indexes = {
            int(line.source_index) for line in selected_lines
            if getattr(line, "source_index", -1) >= 0
        }
        selected = [
            article for index, article in enumerate(articles)
            if index in selected_indexes
        ]
        if not selected:
            return ""

        # A compact OBX document is sufficient for revalidation: the validator
        # consumes bskArticle elements and their source price/article data.
        root = ET.Element("root")
        for article in selected:
            root.append(ET.fromstring(ET.tostring(article, encoding="unicode")))
        return ET.tostring(root, encoding="unicode", xml_declaration=True)

    def export_filtered_obx(
        self,
        source_path: str,
        selected_lines: list[ObxLine],
        target_path: str,
    ) -> int:
        """Export selected source articles and return the number written."""
        if not selected_lines:
            return 0
        xml = self._filtered_obx_document(source_path, selected_lines)
        if not xml:
            return 0
        Path(target_path).write_text(xml, encoding="utf-8")
        return len(selected_lines)

    def _lookup_cache(self) -> dict:
        """Return the in-memory PDM lookup cache shared across OBX runs."""
        cache = getattr(self, "_obx_lookup_cache", None)
        if cache is None:
            cache = {"base_price": {}, "plc": {}, "option_increment": {}}
            self._obx_lookup_cache = cache
        return cache

    def reset_run_lookups(self) -> None:
        """Forget the per-run pricing-site memo; called when a validation run starts."""
        self._lookup_cache().pop("site", None)

    def _validation_cache(self) -> dict[tuple[str, str, str, int | None], SifResult]:
        """Return the in-memory validation-session result cache."""
        cache = getattr(self, "_obx_validation_cache", None)
        if cache is None:
            cache = {}
            self._obx_validation_cache = cache
        return cache

    @staticmethod
    def _cache_key(line: ObxLine, validation_date: str, site: int | None):
        currency, article = ObxValidationService._duplicate_key(line)
        return currency, article, validation_date or "", site

    @staticmethod
    def _copy_cached_result(result: SifResult, seq: int) -> SifResult:
        return SifResult(
            seq=seq, sku=result.sku, currency=result.currency, plc=result.plc,
            qty=result.qty, source_date=result.source_date, sif_price=result.sif_price,
            pdm_price=result.pdm_price, status=result.status, message=result.message,
        )

    def validate(self, currency, lines, site=None, validation_date=None,
                 progress=None, stage=None, on_result=None, operation_control=None):
        def check():
            if operation_control is not None:
                operation_control.checkpoint()
            else:
                from core.cancellation import checkpoint
                checkpoint()

        check()
        pricing = self._pricing_service(operation_control)
        unique_lines, duplicate_groups = self._deduplicate(lines)
        expanded_results: list[SifResult] = []

        # O(1) local lookup instead of scanning unique_lines for every result.
        key_by_seq = {line.seq: self._validation_key(line) for line in unique_lines}
        emitted_unique_seqs: set[int] = set()

        def handle_unique_result(result: SifResult) -> None:
            check()
            if result.seq in emitted_unique_seqs:
                return
            emitted_unique_seqs.add(result.seq)
            key = key_by_seq[result.seq]
            for line in duplicate_groups[key]:
                check()
                mapped = self._result_for_line(result, line)
                expanded_results.append(mapped)
                if on_result is not None:
                    on_result(mapped)

        if site is not None:
            pricing.validate(
                currency, unique_lines, site=site, obx=True,
                validation_date=validation_date, progress=progress, stage=stage,
                on_result=handle_unique_result, operation_control=operation_control,
            ) if operation_control is not None else pricing.validate(
                currency, unique_lines, site=site, obx=True,
                validation_date=validation_date, progress=progress, stage=stage,
                on_result=handle_unique_result,
            )
            check()
            return {currency: site}, sorted(expanded_results, key=lambda r: r.seq)

        from repositories.cancellable_pdm_repository import CancellablePDMRepository
        from repositories.pdm_repository import PDMRepository
        repo = (
            CancellablePDMRepository(self.context, operation_control)
            if operation_control is not None
            else PDMRepository(self.context)
        )
        conn = None

        def connection():
            """Open the lookup connection on first use only: with a validation
            date and an already resolved site nothing here needs the database
            (pricing opens its own connection)."""
            nonlocal conn
            if conn is None:
                conn = repo.get_connection()
            return conn

        try:
            check()
            mydate = pricing._normalise_pricing_date(
                validation_date or pricing._server_date(repo, connection())
            )
            groups: dict[str, list[ObxLine]] = {}
            for line in unique_lines:
                groups.setdefault(line.currency or currency, []).append(line)

            cache = self._validation_cache()
            site_memo = self._lookup_cache().setdefault("site", {})
            sites: dict[str, int | None] = {}
            for cur, group in groups.items():
                if operation_control is not None:
                    operation_control.checkpoint()
                calibration_date = next(
                    (line.source_date for line in group if line.source_date), mydate
                )
                # The pricing site depends only on the currency, so each worker
                # of a run reuses it instead of looking it up again.
                resolved = site_memo.get(cur)
                if resolved is None:
                    resolved = self._resolve_site(
                        cur, group, pricing, repo, connection(), calibration_date
                    )
                    if resolved is not None:
                        site_memo[cur] = resolved
                sites[cur] = resolved

                misses: list[ObxLine] = []
                for line in group:
                    check()
                    cache_key = self._cache_key(line, mydate, resolved)
                    cached = cache.get(cache_key)
                    if cached is None:
                        misses.append(line)
                    else:
                        handle_unique_result(self._copy_cached_result(cached, line.seq))

                if not misses:
                    continue

                next_line_by_seq = {line.seq: line for line in misses}

                def handle_miss_result(result: SifResult) -> None:
                    check()
                    line = next_line_by_seq.get(result.seq)
                    if line is None:
                        return
                    cache_key = self._cache_key(line, mydate, resolved)
                    # This callback is reached only after PDM produced a
                    # completed result, so interrupted work is never cached.
                    cache[cache_key] = self._copy_cached_result(result, result.seq)
                    handle_unique_result(result)

                if operation_control is not None:
                    pricing.validate(
                        cur, misses, site=resolved, obx=True, validation_date=mydate,
                        progress=progress, stage=stage, on_result=handle_miss_result,
                        operation_control=operation_control,
                    )
                else:
                    _, group_results = pricing.validate(
                        cur, misses, site=resolved, obx=True, validation_date=mydate,
                        progress=progress, stage=stage, on_result=handle_miss_result,
                    )
                    callback_seqs = set()
                    for result in group_results:
                        callback_seqs.add(result.seq)
                        handle_miss_result(result)
        finally:
            try:
                if conn is not None:
                    conn.close()
            finally:
                if operation_control is not None:
                    operation_control.unregister_cancel_handler(repo.cancel_active_operation)

        check()
        return sites, sorted(expanded_results, key=lambda r: r.seq)

    def export_csv(self, path, currency, results, elapsed_seconds: float | None = None) -> None:
        """Write the OBX validation report and optionally stamp validation time."""
        self._pricing_service().export_csv(path, currency, results, source_label="OBX")
        if elapsed_seconds is not None:
            import csv
            seconds = max(0, int(elapsed_seconds))
            hours, remainder = divmod(seconds, 3600)
            minutes, secs = divmod(remainder, 60)
            elapsed = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
            with open(path, "a", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow([])
                writer.writerow(["Validation Elapsed Time", elapsed])