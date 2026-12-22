"""Option increment pricing report (offline, from PDM data).

Companion to :mod:`services.varcond_service`. It reports the option-increment
prices (PDM ``ItemOptionValues.IncrementalPrice``) that PDM's *Update pCon
Prices* button applies, per super product and sub-item, straight from the active
snapshot - no database access.

Base article ``$PRICE`` values run through PDM's ``PriceMatrix`` /
``PriceFormula`` / region-``BasePrice`` engine (currency- and site-specific) and
are a separate subsystem; they are NOT included here yet. This report covers the
directly portable increment prices only.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from core.cancellation import (
    OperationCancelled,
    cancellation_scope,
    checkpoint,
    commit,
    current_token,
)

from dataclasses import dataclass, field, replace
from typing import Any, Sequence

from core.errors import PDMQueryError
from models.price_record import PriceRecord
from models.snapshot import Snapshot
from repositories.pdm_repository import GlobalOptionPriceRow, PDMRepository
from services.article_identity import (
    ArticleIdentityReport, build_report, parse_master_prefix_length, parse_prefix_length,
)
from services.base_service import BaseService
from services.pricing_program import validate_pricing_program
from services.varcond_service import VarCondService


PRICING_REVISION = 1


def pricing_requires_recompute(snapshot: Snapshot | None) -> bool:
    """Old, unresolved PDM fabric-family records are historical until recomputed."""
    if snapshot is None or (snapshot.metadata.source or "").upper() == "MDB":
        return False
    if snapshot.generation_program.strip().casefold() not in ("", "revive"):
        return False
    fabric_options = {str(option.id) for option in snapshot.options if option.is_fabric}
    for record in snapshot.price_records:
        if not record.is_global or record.pricing_revision >= PRICING_REVISION:
            continue
        _, space, condition = record.variant_condition.partition(" ")
        option, equals, _ = condition.partition("=")
        _, _, source_condition = record.pdm_lookup_code.partition(" ")
        source_option, source_equals, _ = source_condition.partition("=")
        if source_equals and source_option != option:
            continue  # Already resolved by the earlier source/target-aware implementation.
        if space and equals and option in fabric_options:
            return True
    return False


@dataclass
class PricingLine:
    """One option-value increment price for a sub-item."""

    sub_item: str
    option_id: int | None
    option_name: str
    value_name: str
    code: str
    increment: float | None


@dataclass
class PricingResult:
    """Result of a pricing report run."""

    lines: list[PricingLine] = field(default_factory=list)
    text: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class PriceParams:
    """User inputs mirroring PDM's *Update pCon Prices* form."""

    currency: str = "GBP"           # currency_selector
    mydate: str = ""                # DateTimePicker1, PDM 'dd-MMM-yyyy'
    site_id: int = 1               # site_selector
    valid_from: str = ""            # com_PriceValidFrom
    valid_to: str = ""              # com_PriceValidTo
    program_code: str = ""          # PDM text_programcode / package reg_ProgramCode
    catalogue_id: str | int | None = None
    # Maintenance: the program must be explicit (layout_studio / nevi_enhanced / revive).
    require_program: bool = False


@dataclass
class PriceComputeResult:
    """Outcome of a price computation - the records plus what could not resolve."""

    records: list[PriceRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    # Article-only diagnostics: PDM Item.Notes identity per full item + reasons.
    identity_report: ArticleIdentityReport | None = None
    unresolved_reasons: dict[str, str] = field(default_factory=dict)
    #: Stage-by-stage counts (articles received -> identity -> price lookup -> records).
    summary: dict[str, int] = field(default_factory=dict)
    #: Every imported/loaded article: how it ended ("priced ..." or the exclusion reason).
    article_status: dict[str, str] = field(default_factory=dict)
    #: Article text-block diagnostics (records processed / with / without / unresolved /
    #: conflicts) plus reasons and conflict details.
    text_summary: dict = field(default_factory=dict)


@dataclass
class PriceDiff:
    """Year-over-year comparison of two price baselines."""

    added: list[PriceRecord] = field(default_factory=list)
    changed: list[tuple[PriceRecord, PriceRecord]] = field(default_factory=list)
    removed: list[PriceRecord] = field(default_factory=list)
    unchanged: int = 0

    @property
    def has_changes(self) -> bool:
        return bool(self.added or self.changed or self.removed)


class PricingService(BaseService):
    """Report option-increment prices for super products, offline (PDM data)."""

    #: Concurrent PDM worker connections used per currency by compute_streaming.
    _PRICING_WORKERS = 2

    def generate(self, snapshot: Snapshot | None = None) -> PricingResult:
        """Build the option-increment pricing report from the active snapshot.

        Walks each super product's ``ItemComponents`` sub-items and lists the
        option-value increment prices carried by each sub-item's item prefix.
        """
        snapshot = snapshot if snapshot is not None else self.context.active_snapshot
        result = PricingResult()
        if snapshot is None:
            result.warnings.append("No active snapshot.")
            return result

        components = snapshot.article_components or {}
        increments_by_prefix = snapshot.option_increments or {}
        code_by_id = {
            str(a.id): (a.code or "")
            for a in snapshot.articles
            if a.id is not None
        }

        if not components:
            result.warnings.append(
                "No super-product BOM loaded (ItemComponents) - nothing to price."
            )
        if not increments_by_prefix:
            result.warnings.append(
                "No option increment prices loaded (ItemOptionValues)."
            )

        blocks: list[str] = []
        for article_id, comps in components.items():
            super_code = code_by_id.get(str(article_id), str(article_id))
            block_lines: list[str] = [f"# {super_code}"]
            for comp in comps:
                sub = (comp.get("sub_item") or "").strip()
                if not sub:
                    continue
                incs = increments_by_prefix.get(VarCondService._item_prefix(sub), [])
                if not incs:
                    continue
                block_lines.append(f"  {sub}")
                for inc in incs:
                    line = PricingLine(
                        sub_item=sub,
                        option_id=inc.get("option_id"),
                        option_name=inc.get("option_name", ""),
                        value_name=inc.get("value_name", ""),
                        code=inc.get("code", ""),
                        increment=inc.get("increment"),
                    )
                    result.lines.append(line)
                    inc_text = "" if line.increment is None else f"{line.increment:g}"
                    block_lines.append(
                        f"    [{line.option_id}] {line.option_name} / "
                        f"{line.value_name} ({line.code}) = {inc_text}"
                    )
            if len(block_lines) > 1:
                blocks.append("\r\n".join(block_lines))

        result.text = "\r\n\r\n".join(blocks)
        return result

    # -- price computation (PDM parity, batched) ---------------------------

    def target_currencies(
        self, snapshot: Snapshot, params: PriceParams
    ) -> list[str]:
        """Compute EUR and GBP together, preserving any additional snapshot currencies.

        Price-list selection happens during MDB export, so computation must not
        depend on which price lists happen to be stored in the snapshot. Always
        retain both primary currencies in one snapshot; include other currencies
        already represented by snapshot lists for backward compatibility.
        """
        curs = ["EUR", "GBP"]
        for pl in (getattr(snapshot, "price_lists", None) or []):
            c = (pl.currency or "").strip().upper()
            if c and c not in curs:
                curs.append(c)
        return curs

    def compute(
        self, params: PriceParams, snapshot: Snapshot | None = None
    ) -> PriceComputeResult:
        """Compute OCD price records for the active snapshot (PDM-accurate).

        Classifies every article as super (global) or plain (article) pricing,
        then fetches base and increment prices from PDM. Article increments use
        PDM's inline ``fnGetListPrice`` query; global increments use the
        catalogue-scoped source query. Runs once per price-list currency
        so every list gets its records, fills ``snapshot.price_records`` (the
        persisted baseline) and returns it.
        """
        snapshot = snapshot if snapshot is not None else self.context.active_snapshot
        result = PriceComputeResult()
        if snapshot is None:
            result.warnings.append("No active snapshot.")
            return result
        items, super_codes = self._price_plan(snapshot)
        if not items:
            result.warnings.append("No articles to price.")
            return result
        articles_received = len({a.code for a in (getattr(snapshot, "articles", None) or []) if a.code})
        items, article_of_item = self._expand_mdb_items(snapshot, items, super_codes)

        prefix_by_item = self._prefix_by_item(snapshot)
        # MDB: the stored base is the imported article itself (diagnostics only).
        prefix_by_item.update(
            {full: art for full, art in article_of_item.items() if full not in super_codes}
        )
        currencies = self.target_currencies(snapshot, params)
        program_code = self._resolve_program(params, snapshot)

        all_records: list[PriceRecord] = []
        unresolved: list[str] = []
        repo = PDMRepository(self.context)
        checkpoint()
        conn = repo.get_connection()
        try:
            items, prefix_by_item, report = self._resolve_article_plan(
                repo, conn, items, super_codes, prefix_by_item,
                known_notes=self._snapshot_item_notes(snapshot),
                mdb_prefix_by_item=self._mdb_prefix_lengths(snapshot, article_of_item, super_codes),
            )
            result.identity_report = report
            self._note_unresolved(result, unresolved, report)
            for cur in currencies:
                checkpoint()
                cparams = replace(params, currency=cur, program_code=program_code)
                base_rows = repo.fetch_item_base_prices(
                    items,
                    cur,
                    params.mydate,
                    connection=conn,
                    site_id=params.site_id,
                )
                inc_rows = []
                for item in items:
                    checkpoint()
                    if item in super_codes:
                        inc_rows.extend(
                            repo.fetch_global_option_increment_prices(
                                [item], cur, params.mydate, params.site_id, conn,
                                catalogue_id=self._global_catalogue(snapshot, params),
                                program_code=program_code,
                            )
                        )
                    else:
                        inc_rows.extend(
                            repo.fetch_article_option_increment_prices(
                                [item],
                                cur,
                                params.mydate,
                                params.site_id,
                                conn,
                                program_code=program_code,
                            )
                        )
                records, unres = self.build_records(
                    base_rows, inc_rows, super_codes, prefix_by_item, cparams
                )
                unres = unres + self._missing_base_items(items, super_codes, base_rows, unres)
                self._annotate_report(report, super_codes, base_rows, inc_rows, records, cur)
                all_records.extend(records)
                unresolved.extend(unres)
            self._attach_product_codes(all_records, repo, conn, params.site_id)
        finally:
            conn.close()

        self._finish_summary(result, items, super_codes, article_of_item,
                             articles_received, unresolved, all_records)
        self._resolve_text_blocks(result, snapshot, all_records)
        commit()
        snapshot.price_records = self._accumulate_currencies(
            snapshot.price_records, all_records, currencies
        )
        result.records = all_records
        result.unresolved = unresolved
        routing_warning = self._blank_program_routing_warning(all_records, program_code)
        if routing_warning:
            result.warnings.append(routing_warning)
        if unresolved:
            result.warnings.append(
                f"{len(unresolved)} item(s) had no resolvable PDM list price."
            )
        return result

    def compute_streaming(
        self,
        params: PriceParams,
        snapshot: Snapshot | None = None,
        on_batch=None,
        batch_size: int = 10,
        reporter=None,
    ) -> PriceComputeResult:
        """Compute prices while delivering each completed item to the UI.

        Base prices are fetched in small set-based batches. Upcharge retrieval
        continues to use the existing Article and Global repository methods.
        Up to two batches run concurrently on worker-owned connections; completed
        results are emitted in original item order so the UI stream stays stable.
        """
        snapshot = snapshot if snapshot is not None else self.context.active_snapshot
        result = PriceComputeResult()
        if snapshot is None:
            result.warnings.append("No active snapshot.")
            return result

        items, super_codes = self._price_plan(snapshot)
        if not items:
            result.warnings.append("No articles to price.")
            return result
        articles_received = len({a.code for a in (getattr(snapshot, "articles", None) or []) if a.code})
        items, article_of_item = self._expand_mdb_items(snapshot, items, super_codes)

        prefix_by_item = self._prefix_by_item(snapshot)
        # MDB: the stored base is the imported article itself (diagnostics only).
        prefix_by_item.update(
            {full: art for full, art in article_of_item.items() if full not in super_codes}
        )
        currencies = self.target_currencies(snapshot, params)
        program_code = self._resolve_program(params, snapshot)
        unresolved: list[str] = []

        # Same authoritative article resolver as compute(): PDM Item.Notes decide the
        # base article. A short-lived connection; workers open their own afterwards.
        _id_repo = PDMRepository(self.context)
        checkpoint()
        if any(i not in super_codes for i in items):
            _id_conn = _id_repo.get_connection()
            try:
                items, prefix_by_item, report = self._resolve_article_plan(
                    _id_repo, _id_conn, items, super_codes, prefix_by_item,
                    known_notes=self._snapshot_item_notes(snapshot),
                    mdb_prefix_by_item=self._mdb_prefix_lengths(snapshot, article_of_item, super_codes),
                )
            finally:
                _id_conn.close()
        else:  # global-only run: no article identities, no extra connection
            items, prefix_by_item, report = self._resolve_article_plan(
                _id_repo, None, items, super_codes, prefix_by_item
            )
        result.identity_report = report
        self._note_unresolved(result, unresolved, report)

        product_by_item = {
            a.code: str(a.product_id)
            for a in snapshot.articles
            if a.code is not None and a.product_id is not None
        }
        total_products = len({
            str(a.product_id)
            for a in snapshot.articles
            if a.product_id is not None
        })
        products_seen: set[str] = set()

        all_records: list[PriceRecord] = []
        n = len(items)
        step = max(1, batch_size)
        ncur = max(1, len(currencies))

        if reporter is not None:
            # Progress is now item-granular: every completed item advances the
            # reporter and can be reflected in the table immediately.
            reporter.begin(n * ncur, title="Computing Prices",
                           subject=" + ".join(currencies) or params.currency)
            reporter.note("Connecting to PDM...")

        repo = PDMRepository(self.context)
        checkpoint()
        # Workers own their connections. The coordinator opens one only after
        # pricing completes, avoiding an idle third connection during the batch.
        token = current_token()
        if reporter is not None:
            reporter.note("Preparing pricing workers...")

        # Each worker thread opens its PDM connection once and reuses it for
        # every batch it prices (a connect costs far more than a query on a
        # remote PDM). Connections are never shared across threads and all are
        # closed when the currency's executor has finished.
        worker_state = threading.local()
        opened_connections: list = []
        opened_lock = threading.Lock()

        def worker_connection():
            entry = getattr(worker_state, "entry", None)
            if entry is None:
                worker_repo = PDMRepository(self.context)
                worker_conn = worker_repo.get_connection()
                with opened_lock:
                    opened_connections.append(worker_conn)
                entry = worker_state.entry = (worker_repo, worker_conn)
            return entry

        def close_worker_connections() -> None:
            with opened_lock:
                connections = list(opened_connections)
                opened_connections.clear()
            for connection in connections:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001 - closing must not mask the result
                    pass

        def price_chunk(start: int, chunk: list[str], currency: str, cparams):
            """Run one existing pricing batch on this worker's PDM connection."""
            with cancellation_scope(token):
                worker_repo, worker_conn = worker_connection()
                checkpoint()
                base_rows = worker_repo.fetch_item_base_prices(
                    chunk,
                    currency,
                    params.mydate,
                    worker_conn,
                    site_id=params.site_id,
                )
                # A database call cannot be interrupted safely; observe
                # cancellation immediately when it returns, before touching
                # its result or issuing any further query.
                checkpoint()
                base_by_item = {str(row.Item): row for row in base_rows}
                # Article upcharges for the whole batch in one round trip
                # (same SQL and rows as the per-item query, grouped by item).
                article_items = [i for i in chunk if i not in super_codes]
                article_inc_by_item: dict[str, list] = {}
                if article_items:
                    for inc_row in worker_repo.fetch_article_option_increment_prices(
                        article_items,
                        currency,
                        params.mydate,
                        params.site_id,
                        worker_conn,
                        program_code=program_code,
                    ):
                        article_inc_by_item.setdefault(str(inc_row.Item), []).append(inc_row)
                    checkpoint()
                # Global source rows for every global item in the batch share
                # one set-based query (same rows as the per-item query).
                global_items = [i for i in chunk if i in super_codes]
                global_inc_by_item: dict[str, list] = {}
                if global_items:
                    global_inc_by_item = (
                        worker_repo.fetch_global_option_increment_prices_by_item(
                            global_items, currency, params.mydate, params.site_id,
                            worker_conn,
                            catalogue_id=self._global_catalogue(snapshot, params),
                            program_code=program_code,
                        )
                    )
                    checkpoint()
                completed = []
                for item in chunk:
                    checkpoint()
                    if item in super_codes:
                        inc_rows = global_inc_by_item.get(str(item), [])
                    else:
                        inc_rows = article_inc_by_item.get(str(item), [])
                    checkpoint()
                    base_row = base_by_item.get(str(item))
                    base_list = [base_row] if base_row is not None else []
                    records, unres = self.build_records(
                        base_list,
                        inc_rows,
                        super_codes,
                        prefix_by_item,
                        cparams,
                    )
                    unres = unres + self._missing_base_items(
                        [item], super_codes, base_list, unres
                    )
                    completed.append((item, records, unres, base_list, inc_rows))
                return start, completed

        for cur_index, cur in enumerate(currencies):
            checkpoint()
            cparams = replace(params, currency=cur, program_code=program_code)
            chunks = [
                (start, items[start:start + step])
                for start in range(0, n, step)
            ]
            worker_count = min(self._PRICING_WORKERS, len(chunks))
            if reporter is not None:
                reporter.note(
                    f"Pricing {cur}: processing {len(chunks)} batches "
                    f"with {worker_count} worker(s)..."
                )

            # executor.map yields in submission order. Workers may finish in
            # a different order, but records and UI batches remain in the
            # original PDM item order.
            try:
                with ThreadPoolExecutor(max_workers=worker_count) as executor:
                    futures = executor.map(
                        lambda batch: price_chunk(
                            batch[0], batch[1], cur, cparams
                        ),
                        chunks,
                    )
                    for start, completed in futures:
                        checkpoint()
                        for offset, (item, records, unres, b_rows, i_rows) in enumerate(completed):
                            item_no = start + offset + 1
                            self._annotate_report(report, super_codes, b_rows, i_rows, records, cur)
                            all_records.extend(records)
                            unresolved.extend(unres)

                            # Preserve item-granular UI streaming and progress.
                            if on_batch is not None and records:
                                on_batch(records)

                            pid = product_by_item.get(item)
                            if pid:
                                products_seen.add(pid)

                            if reporter is not None:
                                overall_processed = cur_index * n + item_no
                                reporter.advance(
                                    f"Pricing {cur} (currency {cur_index + 1}/{ncur})"
                                    f" · {item_no}/{n} items"
                                    f" · overall {overall_processed}/{n * ncur}"
                                    " · base + upcharge prices"
                                )
                                reporter.set_metrics([
                                    ("currency_items", f"{cur} Items",
                                     item_no, f" / {n}"),
                                    ("items", "Items Priced",
                                     overall_processed, f" / {n * ncur}"),
                                    ("records", "Price Records",
                                     len(all_records), ""),
                                    ("products", "Products",
                                     len(products_seen), f" / {total_products}"),
                                    ("unresolved", "Unresolved",
                                     len(unresolved), ""),
                                ])
            finally:
                close_worker_connections()

        if all_records:
            checkpoint()
            conn = repo.get_connection()
            try:
                self._attach_product_codes(all_records, repo, conn, params.site_id)
            finally:
                conn.close()


        self._finish_summary(result, items, super_codes, article_of_item,
                             articles_received, unresolved, all_records)
        self._resolve_text_blocks(result, snapshot, all_records)
        commit()
        snapshot.price_records = self._accumulate_currencies(
            snapshot.price_records, all_records, currencies
        )
        result.records = all_records
        result.unresolved = unresolved
        routing_warning = self._blank_program_routing_warning(all_records, program_code)
        if routing_warning:
            result.warnings.append(routing_warning)
        if unresolved:
            result.warnings.append(
                f"{len(unresolved)} item(s) had no resolvable PDM list price."
            )
        if reporter is not None:
            reporter.finish(
                True, f"Priced {n} items · {len(all_records)} records"
            )
        return result

    # -- article identity (PDM Item.Notes authoritative; article branch only) ----------

    _NOTES_CHUNK = 100

    @staticmethod
    def _snapshot_item_notes(snapshot: Snapshot) -> dict[str, str]:
        """``Item.Notes`` a PDM-loaded snapshot already holds, per full item code.

        Only non-empty Notes that carry a valid prefix-length token are returned, so an
        item whose Notes are missing/invalid is still looked up in PDM (and reported) as
        before. MDB-sourced articles never qualify: their Notes are not PDM's.
        """
        out: dict[str, str] = {}
        for article in getattr(snapshot, "articles", None) or []:
            notes = getattr(article, "notes", "") or ""
            if (getattr(article, "source", "") == "PDM" and article.code and notes.strip()
                    and parse_prefix_length(notes) is not None):
                out[str(article.code)] = notes
        return out

    def _resolve_article_plan(
        self, repo, conn, items: list[str], super_codes: set[str],
        prefix_by_item: dict[str, str], known_notes: dict[str, str] | None = None,
        mdb_prefix_by_item: dict[str, int] | None = None,
    ) -> tuple[list[str], dict[str, str], ArticleIdentityReport]:
        """Resolve every ARTICLE item's base article from PDM ``Item.Notes``.

        Global/super items (``super_codes``) are left untouched. Returns the items still
        to price (unresolved articles are dropped and reported, never guessed), a copy of
        ``prefix_by_item`` overridden with the PDM-derived bases, and the diagnostics.
        Shared by :meth:`compute` and :meth:`compute_streaming`."""
        article_items = list(dict.fromkeys(i for i in items if i not in super_codes))
        notes_by_item: dict[str, str | None] = {}
        # Notes the PDM snapshot already carries are not fetched a second time.
        known = known_notes or {}
        for item in article_items:
            if item in known:
                notes_by_item[item] = known[item]
        to_fetch = [i for i in article_items if i not in notes_by_item]
        for start in range(0, len(to_fetch), self._NOTES_CHUNK):
            checkpoint()
            rows = repo.fetch_item_notes(to_fetch[start:start + self._NOTES_CHUNK], conn)
            checkpoint()
            for row in rows:
                notes_by_item[str(row.Item)] = getattr(row, "Notes", None)
        fallback_by_item = self._master_fallbacks(repo, conn, article_items, notes_by_item)
        report = build_report(article_items, notes_by_item, prefix_by_item, fallback_by_item,
                              mdb_prefix_by_item)
        new_prefix = dict(prefix_by_item)
        priced: list[str] = []
        for item in items:
            if item in super_codes:
                priced.append(item)
                continue
            ident = report.identities[item]
            if ident.resolved:
                new_prefix[item] = ident.base_article
                priced.append(item)
        return priced, new_prefix, report

    @staticmethod
    def _mdb_prefix_lengths(snapshot, article_of_item, super_codes) -> dict[str, int]:
        """Last-resort prefix length of an MDB-sourced item: the length of its MDB base article.

        Used only when PDM ``Item.Notes`` and the category master item give no length (a new
        series whose items carry no Notes); PDM-derived lengths always win. Empty for non-MDB."""
        if getattr(getattr(snapshot, "metadata", None), "source", "") != "MDB":
            return {}
        return {full: len(art) for full, art in article_of_item.items()
                if full not in super_codes and art and full.startswith(art)}

    def _master_fallbacks(self, repo, conn, article_items, notes_by_item) -> dict[str, int | None]:
        """Legacy ``getPConPrefixLengthByCategory`` per item found in PDM: the category's
        ``CADImage2D='master'`` item Notes (first token). ``None`` when unavailable."""
        found = [i for i in article_items if i in notes_by_item]
        category_by_item: dict[str, Any] = {}
        for start in range(0, len(found), self._NOTES_CHUNK):
            checkpoint()
            for row in repo.fetch_item_categories(found[start:start + self._NOTES_CHUNK], conn):
                category_by_item[str(row.Item)] = getattr(row, "ProductCategoryId", None)
        categories = sorted({str(c) for c in category_by_item.values() if c is not None})
        master_by_category: dict[str, int] = {}
        if categories:
            checkpoint()
            for row in repo.fetch_category_master_notes(categories, conn):
                length = parse_master_prefix_length(getattr(row, "Notes", None))
                if length is not None:
                    master_by_category[str(row.ProductCategoryId)] = length
        checkpoint()
        return {
            item: master_by_category.get(str(category_by_item.get(item)))
            for item in found
        }

    @staticmethod
    def _note_unresolved(result: PriceComputeResult, unresolved: list[str],
                         report: ArticleIdentityReport) -> None:
        for ident in report.identities.values():
            if not ident.resolved:
                unresolved.append(ident.full_item)
                result.unresolved_reasons[ident.full_item] = ident.reason
        for line in report.fallback_lines():
            result.warnings.append(f"Prefix length from legacy master-item fallback: {line}")
        for line in report.conflicts:
            result.warnings.append(f"Article identity differs from MDB: {line}")
        if report.duplicates:
            result.warnings.append(
                f"{len(report.duplicates)} duplicate full item code(s) were priced once."
            )

    @staticmethod
    def _missing_base_items(items, super_codes, base_rows, already: list[str]) -> list[str]:
        """Article items PDM returned no price row for (previously dropped silently)."""
        got = {str(r.Item) for r in base_rows if r is not None}
        return [
            i for i in items
            if i not in super_codes and i not in got and i not in already
        ]

    @staticmethod
    def _annotate_report(report, super_codes, base_rows, inc_rows, records, currency: str = "") -> None:
        for row in base_rows:
            ident = report.identities.get(str(row.Item))
            if ident is not None and row.price not in (None, ""):
                ident.base_price = float(row.price)
        for row in inc_rows:
            ident = report.identities.get(str(row.Item))
            if ident is not None and getattr(row, "IncPrice", None) not in (None, ""):
                code = str(getattr(row, "Code", getattr(row, "OrderCodeValue2", ""))).replace("#", "")
                ident.increments.append((f"{currency} {row.OptionId}={code}".strip(), float(row.IncPrice)))
        for rec in records:
            if rec.is_global or rec.level != "B":
                continue
            ident = report.identities.get(rec.article_code + rec.variant_condition)
            if ident is not None:
                ident.final_identity = (rec.article_code, rec.variant_condition)

    def _expand_mdb_items(
        self, snapshot: Snapshot, items: list[str], super_codes: set[str]
    ) -> tuple[list[str], dict[str, str]]:
        """Full PDM item codes for an imported MDB's article inventory.

        An MDB stores BASE articles (``AER1A11``); PDM prices FULL items (base + the
        base price's variant condition, ``AER1A11AF``). The MDB's own level-``B`` price
        rows supply those variant conditions, so ``code + condition`` rebuilds each
        full item (PDM ``UpdatePConItemPrice`` does the reverse split). An article with
        no ``B`` row is priced as its own code and reported if PDM does not know it.
        Returns ``(items, {full item: MDB article})``. No-op for non-MDB snapshots and
        for global items; the MDB inventory itself is never modified.
        """
        article_of_item = {i: i for i in items}
        if getattr(getattr(snapshot, "metadata", None), "source", "") != "MDB":
            return items, article_of_item
        conds: dict[str, list[str]] = {}
        for rec in getattr(snapshot, "price_records", None) or []:
            if rec.is_global or (rec.level or "").upper() != "B" or not rec.article_code:
                continue
            vc = (rec.variant_condition or "").strip()
            if "=" in vc or " " in vc:
                continue  # a surcharge-style condition, not a base-item suffix
            bucket = conds.setdefault(rec.article_code, [])
            if vc not in bucket:
                bucket.append(vc)
        out: list[str] = []
        article_of_item = {}
        for code in items:
            if code in super_codes:
                out.append(code)
                article_of_item[code] = code
                continue
            for vc in conds.get(code) or [""]:
                full = code + vc
                if full not in article_of_item:
                    out.append(full)
                    article_of_item[full] = code
        return out, article_of_item

    @staticmethod
    def _resolve_text_blocks(result, snapshot, records) -> None:
        """Attach the MDB's ``price`` text blocks to article upcharge records.

        Runs after pricing, on the finished records, with the snapshot's imported price
        rows as the baseline (read before they are replaced), so ``compute`` and
        ``compute_streaming`` share it. Does not touch values or identities."""
        from services.price_text_blocks import name_key, resolve_article_text_blocks

        price_texts = {
            name_key(t.name): (t.en or "")
            for t in (getattr(snapshot, "text_blocks", None) or [])
            if (getattr(t, "type_code", "") or "").lower() == "price"
        }
        info = resolve_article_text_blocks(
            records, getattr(snapshot, "price_records", None) or [], price_texts,
            getattr(snapshot, "price_text_names_by_id", None) or None)
        result.text_summary = info
        if info["conflicts"]:
            result.warnings.append(
                f"{info['conflicts']} article text-block conflict(s); the MDB link was kept: "
                + "; ".join(info["conflict_details"][:3]))
        if info.get("mislinked_baseline_rows"):
            result.warnings.append(
                f"{info['mislinked_baseline_rows']} existing MDB upcharge row(s) link a text block "
                "named for a different option (left unchanged): "
                + "; ".join(info["mislinked_details"][:3]))
        if info["unresolved"]:
            result.warnings.append(
                f"{info['unresolved']} upcharge record(s) have no text block: "
                + "; ".join(f"{n} x {r}" for r, n in sorted(info["reasons"].items())
                            if r != "base price rows carry no text block"))

    def _finish_summary(self, result, items, super_codes, article_of_item,
                        articles_received, unresolved, records) -> None:
        """Stage counts + a reason for every article that produced no price record."""
        report = result.identity_report
        art_items = [i for i in items if i not in super_codes]
        ids = [report.identities[i] for i in report.identities]
        # Items that never reached the price lookup were dropped at identity resolution.
        for item in unresolved:
            result.unresolved_reasons.setdefault(
                item, "PDM returned no list price (no row, or NULL/blank price)")
        sent_to_lookup = [i for i in art_items if report.identities.get(i) is None
                          or report.identities[i].resolved]
        result.summary = {
            "articles_received": articles_received,
            "full_items_for_identity": len(report.identities),
            "identity_resolved": sum(1 for i in ids if i.resolved),
            "via_pdm_notes": sum(1 for i in ids if i.source == "pdm_notes"),
            "via_master_fallback": sum(1 for i in ids if i.source == "legacy_master_item_fallback"),
            "identity_unresolved": sum(1 for i in ids if not i.resolved),
            "sent_to_price_lookup": len(sent_to_lookup),
            "with_price": sum(1 for i in ids if i.base_price is not None),
            "without_price": sum(
                1 for i in ids if i.resolved and i.base_price is None),
            "price_records": len(records),
        }
        by_article: dict[str, list[str]] = {}
        for full in report.identities:  # every article item, incl. those dropped at identity
            by_article.setdefault(article_of_item.get(full, full), []).append(full)
        priced_full = {f for f, i in report.identities.items() if i.base_price is not None}
        for art, fulls in by_article.items():
            ok = [f for f in fulls if f in priced_full]
            if ok:
                result.article_status[art] = f"priced ({len(ok)}/{len(fulls)} full items)"
            else:
                reasons = sorted({result.unresolved_reasons.get(f, "no price") for f in fulls})
                result.article_status[art] = "excluded: " + "; ".join(reasons)
        if report.identities:
            n_ex = sum(1 for v in result.article_status.values() if v.startswith("excluded"))
            if n_ex:
                result.warnings.append(
                    f"{n_ex} of {len(result.article_status)} article(s) produced no price "
                    "record; see PriceComputeResult.article_status for each reason."
                )

    @staticmethod
    def _resolve_program(params: PriceParams, snapshot: Snapshot) -> str:
        program = (
            params.program_code or getattr(snapshot, "generation_program", "") or ""
        ).strip()
        if params.require_program:
            return validate_pricing_program(program)  # raises PricingProgramError
        return program

    @staticmethod
    def _blank_program_routing_warning(records, program_code: str) -> str:
        """Explain fabric-family target routing that happened only because no program was set.

        A blank program keeps the historic Revive-style Fabric Type -> Colour routing (source ``8=`` priced,
        target ``28=`` exported). Series such as Layout Studio and Nevi keep ``8=`` in their MDBs, so for them
        the routed rows cannot match the existing rows and the export is (correctly) blocked.
        """
        if (program_code or "").strip():
            return ""
        routed = 0
        for record in records:
            if not record.is_global:
                continue
            _, _, target = record.variant_condition.partition(" ")
            _, _, source = record.pdm_lookup_code.partition(" ")
            if target.partition("=")[0] != source.partition("=")[0] and "=" in source:
                routed += 1
        if not routed:
            return ""
        return (
            f"{routed} global price record(s) were routed from the priced Fabric Type option to its colour "
            "option because no Program is set (Review > Generation > Program). Set the series program "
            "(for example layout_studio or nevi_enhanced) and recompute if the target MDB keeps the "
            "priced option ids; the export is blocked when the routed rows do not match existing MDB rows."
        )

    @staticmethod
    def _global_catalogue(snapshot: Snapshot, params: PriceParams) -> str | int:
        catalogue = params.catalogue_id
        if catalogue is None:
            catalogue = getattr(snapshot.product, "catalogue_id", None)
        if catalogue is None or str(catalogue).strip() == "":
            raise PDMQueryError("Global pricing requires the selected catalogue.")
        return catalogue

    @staticmethod
    def _attach_product_codes(records, repo, conn, site_id) -> None:
        """Fill ``product_code`` on global records: PDM's price-text label needs it.
        A lookup failure only leaves the field empty (the exporter reports it)."""
        items = sorted({r.source_item or r.variant_condition.split(" ", 1)[0]
                        for r in records if r.is_global})
        if not items or not hasattr(repo, "fetch_item_product_codes"):
            return
        try:
            codes = {str(r.Item): str(r.Product_Code or "")
                     for r in repo.fetch_item_product_codes(items, site_id, conn)}
        except OperationCancelled:
            raise
        except Exception:
            return
        for r in records:
            if r.is_global:
                r.product_code = codes.get(
                    r.source_item or r.variant_condition.split(" ", 1)[0], ""
                )

    @staticmethod
    def _accumulate_currencies(
        existing: Sequence[Any], new: Sequence[Any], currencies: Sequence[str]
    ) -> list[Any]:
        """Replace every computed currency in the persisted records, keeping any
        other currencies so untouched price lists stay intact."""
        curs = {(c or "").upper() for c in currencies}
        kept = [r for r in existing if (r.currency or "").upper() not in curs]
        return kept + list(new)

    @staticmethod
    def _accumulate_by_currency(
        existing: Sequence[Any], new: Sequence[Any], currency: str
    ) -> list[Any]:
        """Replace only this run's currency in the persisted records, keeping other
        currencies so multiple price lists (e.g. EUR + GBP) coexist in one snapshot."""
        cur = (currency or "").upper()
        kept = [r for r in existing if (r.currency or "").upper() != cur]
        return kept + list(new)

    @staticmethod
    def build_records(
        base_rows: Sequence[Any],
        inc_rows: Sequence[Any],
        super_codes: set[str],
        prefix_by_item: dict[str, str],
        params: PriceParams,
    ) -> tuple[list[PriceRecord], list[str]]:
        """Turn PDM price rows into OCD ``PriceRecord``s (pure, no DB access).

        Base rows become either a ``tCOMd_GlobalPrice`` row (super product,
        variant condition = the full item) or a ``tCOMd_Price`` level-``B`` base
        record. Article increments become level-``X`` upcharges keyed to the
        base article. Global option increments use the target condition generated
        by PDM's missing-Global-record path, including for component items; their
        update-worker lookup key remains separate metadata.
        """
        records: list[PriceRecord] = []
        unresolved: list[str] = []
        for row in base_rows:
            item = str(row.Item)
            raw = row.price
            if raw is None or str(raw).strip() == "":
                unresolved.append(item)
                continue
            value = float(raw)
            if item in super_codes:
                records.append(
                    PriceRecord(
                        is_global=True,
                        article_code="",
                        variant_condition=item,
                        level="",
                        value=value,
                        currency=params.currency,
                        valid_from=params.valid_from,
                        valid_to=params.valid_to,
                        source_item=item,
                        pdm_lookup_code=item,
                    )
                )
            else:
                # Slice the article number at the set base length: the base
                # article is the prefix; the trailing dimension characters become
                # the base price variant condition (PDM: NOALE2 + "11").
                prefix = prefix_by_item.get(item) or item
                sliced = item[len(prefix):] if item.startswith(prefix) else ""
                records.append(
                    PriceRecord(
                        is_global=False,
                        article_code=prefix,
                        variant_condition=sliced,
                        level="B",
                        value=value,
                        currency=params.currency,
                        valid_from=params.valid_from,
                        valid_to=params.valid_to,
                    )
                )

        for row in inc_rows:
            item = str(row.Item)
            raw = row.IncPrice
            if raw is None or str(raw).strip() == "":
                continue
            code = str(getattr(row, "Code", getattr(row, "OrderCodeValue2", ""))).replace("#", "")
            if item in super_codes or isinstance(row, GlobalOptionPriceRow):
                target_option = row.OptionId
                source_lookup = str(getattr(row, "LookupCode", ""))
                if isinstance(row, GlobalOptionPriceRow) and row.TargetOptionId is not None:
                    target_option = row.TargetOptionId
                    # Retain the priced family identity separately from its colour target.
                    source_lookup = f"{item} {row.OptionId}={row.Code}"
                # PDM's missing-record path uses the raw suffix for memo.
                if (
                    isinstance(row, GlobalOptionPriceRow)
                    and params.program_code == "memo"
                ):
                    condition = f"{item}{code}"
                else:
                    condition = f"{item} {target_option}={code}"
                records.append(
                    PriceRecord(
                        is_global=True,
                        article_code="",
                        variant_condition=condition,
                        level="",
                        value=float(raw),
                        currency=params.currency,
                        valid_from=params.valid_from,
                        valid_to=params.valid_to,
                        source_item=item,
                        pdm_lookup_code=source_lookup,
                    )
                )
                continue
            prefix = prefix_by_item.get(item) or PricingService._article_prefix(
                item, None
            )
            suffix = item[len(prefix):] if item.startswith(prefix) else ""
            varcond = f"{suffix} {row.OptionId}={code}"
            records.append(
                PriceRecord(
                    is_global=False,
                    article_code=prefix,
                    variant_condition=varcond,
                    level="X",
                    value=float(raw),
                    currency=params.currency,
                    valid_from=params.valid_from,
                    valid_to=params.valid_to,
                )
            )
        for record in records:
            record.pricing_revision = PRICING_REVISION
        return records, unresolved

    @staticmethod
    def diff(
        baseline: Sequence[PriceRecord], current: Sequence[PriceRecord]
    ) -> PriceDiff:
        """Compare two price baselines (year-over-year): what to push to OCD.

        Keys on everything but the value, so only genuinely changed cells fall
        into ``changed``; unchanged cells are counted and skipped on export.
        """
        base_by_key = {r.key(): r for r in baseline}
        cur_by_key = {r.key(): r for r in current}
        out = PriceDiff()
        for key, rec in cur_by_key.items():
            prev = base_by_key.get(key)
            if prev is None:
                out.added.append(rec)
            elif prev.value != rec.value:
                out.changed.append((prev, rec))
            else:
                out.unchanged += 1
        for key, rec in base_by_key.items():
            if key not in cur_by_key:
                out.removed.append(rec)
        return out
    # -- classification helpers --------------------------------------------

    @staticmethod
    def _article_prefix(item: str, prefix_length: int | None) -> str:
        """Base article prefix (PDM ``text3``): fixed length, else up to first ``.``."""
        item = item or ""
        if prefix_length and 0 < prefix_length <= len(item):
            return item[:prefix_length]
        dot = item.find(".")
        if -1 < dot < len(item) - 1:
            return item[: dot + 1]
        return item

    def _prefix_by_item(self, snapshot: Snapshot) -> dict[str, str]:
        """Article code -> base article, following the canonical base identity.

        Prices are keyed by the base article and carry ``item[len(base):]`` as their variant
        condition, so computing them from the same base the Article workflow and the MDB export
        use keeps both consistent by construction. Engineering members take their canonical base
        (``reduced_article``, then ``base_length_overrides``, then :meth:`_set_prefix_by_item`);
        any other article keeps the set/prefix/dot rule.
        """
        from services.engineering.base_identity import resolve_base_identities

        legacy = self._set_prefix_by_item(snapshot)
        identities = resolve_base_identities(snapshot, legacy)
        if not identities.by_article:
            return legacy
        out = dict(legacy)
        for article in snapshot.articles:
            base = identities.base_of(article.id) if article.id is not None else ""
            if base and article.code:
                out[article.code] = base
        return out

    def _set_prefix_by_item(self, snapshot: Snapshot) -> dict[str, str]:
        """Map each article code to its base prefix (PDM ``text3``) - tier 3 of the base rule.

        The prefix length is the article set's ``base_length`` (the tool's
        authoritative slice point, equivalent to PDM's ``Item.Notes`` prefix
        length): base article = ``code[:base_length]`` and the remaining
        characters become the price variant condition (dimension codes). Falls
        back to the PDM ``article_prefix_length`` and then the ``.`` rule for any
        article not covered by a set.
        """
        out: dict[str, str] = {}
        overrides = getattr(snapshot, "base_length_overrides", None) or {}
        code_by_id = {str(a.id): a.code for a in snapshot.articles if a.code}
        for s in snapshot.article_sets:
            blen = s.base_length or 0
            for aid in s.article_ids:
                code = code_by_id.get(str(aid))
                if not code:
                    continue
                out[code] = self._sliced_base(code, overrides, blen)
        len_by_id = snapshot.article_prefix_length or {}
        for a in snapshot.articles:
            if a.code and a.code not in out:
                ov = overrides.get(a.code)
                if ov and 0 < ov < len(a.code):
                    out[a.code] = a.code[:ov]
                else:
                    out[a.code] = self._article_prefix(a.code, len_by_id.get(str(a.id)))
        return out

    @staticmethod
    def _sliced_base(code: str, overrides: dict[str, int], base_length: int) -> str:
        """Base article for a code: the registry override when present (standardise
        to CAD), else the article-set base length."""
        ov = overrides.get(code)
        if ov and 0 < ov < len(code):
            return code[:ov]
        return code[:base_length] if 0 < base_length < len(code) else code

    def _super_product_ids(self, snapshot: Snapshot) -> set[str]:
        """Ids of the snapshot's super products (drives global pricing)."""
        return {
            str(p.id)
            for p in self._snapshot_products(snapshot)
            if getattr(p, "id", None) is not None
            and getattr(p, "is_super_product", False)
        }

    def _super_item_codes(self, snapshot: Snapshot) -> set[str]:
        """Article codes whose product is a super product.

        Super pricing is decided by the PRODUCT, not the individual item; the
        per-item ``is_super_item`` flag and the ``ItemComponents`` BOM are not
        used for this decision.
        """
        super_pids = self._super_product_ids(snapshot)
        if not super_pids:
            return set()
        return {
            a.code for a in snapshot.articles
            if a.code and str(a.product_id) in super_pids
        }

    def _price_plan(self, snapshot: Snapshot) -> tuple[list[str], set[str]]:
        """Return ``(items_to_price, super_codes)`` for a compute run.

        A non-super product prices each of its articles as a sliced article
        (base + upcharge). A super product does NOT price its own super item;
        instead it prices its ``ItemComponents`` - every component article
        number is fetched and emitted as a GLOBAL price (the component code is
        the variant condition), carrying that component's option increments.
        This mirrors PDM's per-component super-product price report.

        A super item is any BOM parent (it has components) or an article of a
        super product - PDM sets IsSuperProduct iff an item has components, so
        the two are equivalent. A super item is never priced as a base article,
        and a component code is never priced as a base article (only globally),
        so the super item and its components are never both charged.
        """
        super_pids = self._super_product_ids(snapshot)
        components = snapshot.article_components or {}

        # BOM parents (super items): their own article number is never priced.
        super_item_ids = {str(k) for k in components.keys()}

        # Every component article number, in BOM order (priced globally only).
        component_codes: list[str] = []
        component_set: set[str] = set()
        for comps in components.values():
            for comp in comps:
                sub = (comp.get("sub_item") or "").strip()
                if sub and sub not in component_set:
                    component_codes.append(sub)
                    component_set.add(sub)

        items: list[str] = []
        super_codes: set[str] = set()
        seen: set[str] = set()

        # Non-super base articles: skip super items and any component code.
        for a in snapshot.articles:
            code = a.code
            if not code or code in seen:
                continue
            if str(a.id) in super_item_ids or str(a.product_id) in super_pids:
                continue  # super item -> priced via its components, not directly
            if code in component_set:
                continue  # a component -> priced globally below, never as base
            items.append(code)
            seen.add(code)

        # Components -> global (the component code is the variant condition).
        for sub in component_codes:
            if sub not in seen:
                items.append(sub)
                seen.add(sub)
            super_codes.add(sub)
        return items, super_codes

    @staticmethod
    def _snapshot_products(snapshot: Snapshot) -> list:
        """The product objects known for the snapshot (its primary product),
        read for each product's ``is_super_product`` flag."""
        primary = getattr(snapshot, "product", None)
        return [primary] if primary is not None else []