"""Populate the normal PDM snapshot from an imported MDB's article inventory.

Flow: MDB inventory -> matching PDM items (read-only) -> article identity
(``Item.Notes`` first, category master-item fallback, then exact MDB article prefix) ->
reconciliation -> the EXISTING family snapshot builder
(``PDMService.load_family_articles`` + ``load_family_details``) -> the
EXISTING engineering initialisation -> published through
``ApplicationContext.register_pdm_snapshot`` like any other PDM load.

Nothing here creates a bespoke snapshot type, opens another PDM connection
mechanism, writes to PDM, or modifies the MDB snapshot. A partial retrieval is
reported as partial and is never published as a PDM snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from core.cancellation import OperationCancelled, current_token
from models.mdb_pdm_reconciliation import (
    BASE_LENGTH_MISMATCH, FETCH_FAILED, IDENTITY_UNRESOLVED, MATCHED, MISSING_IN_PDM,
    NOT_CHECKED, STATE_COMPLETE, STATE_EMPTY, STATE_FAILED, STATE_PARTIAL,
    STATE_SKIPPED, ArticleReconciliation, MdbInventoryEntry, MdbPdmReconciliation,
)
from models.product import Product
from models.snapshot import Snapshot
from services.article_identity import (
    SOURCE_FALLBACK, SOURCE_MDB_PREFIX, SOURCE_NOTES, parse_master_prefix_length,
    resolve_article_identity,
)
from services.base_service import BaseService

_MISMATCH_NOTE = "PDM base length {pdm} differs from MDB base length {mdb} ({items})"

# Product IDs can become visible in the item-prefix query before the product
# registry/search endpoint is ready to return their catalogue metadata. Give
# those IDs a short, bounded settling window before reporting them as failed.


@dataclass
class EnrichmentOutcome:
    """Result of :meth:`MdbPdmEnrichmentService.build` (worker-safe, nothing registered)."""

    reconciliation: MdbPdmReconciliation
    snapshot: Snapshot | None = None
    products: list[Product] = field(default_factory=list)

    @property
    def publishable(self) -> bool:
        return self.snapshot is not None and self.reconciliation.state == STATE_COMPLETE


class MdbPdmEnrichmentService(BaseService):
    """MDB inventory -> PDM records -> normal PDM snapshot."""

    # -- inventory ------------------------------------------------------------
    @staticmethod
    def extract_inventory(mdb: Snapshot) -> dict[str, MdbInventoryEntry]:
        """Read-only view of the MDB's base articles (the MDB snapshot is not touched)."""
        conds: dict[str, list[str]] = {}
        counts: dict[str, list[int]] = {}
        for rec in getattr(mdb, "price_records", None) or []:
            if rec.is_global or not rec.article_code:
                continue
            c = counts.setdefault(rec.article_code, [0, 0])
            c[0] += 1
            if (rec.level or "").upper() == "B":
                c[1] += 1
                vc = (rec.variant_condition or "").strip()
                if "=" not in vc and " " not in vc:
                    bucket = conds.setdefault(rec.article_code, [])
                    if vc not in bucket:
                        bucket.append(vc)
        schemes = getattr(mdb, "article_code_scheme_ids", None) or {}
        classes = getattr(mdb, "article_class_ids", None) or {}
        inventory: dict[str, MdbInventoryEntry] = {}
        for article in getattr(mdb, "articles", None) or []:
            code = str(article.code or "").strip()
            if not code or code in inventory:
                continue
            aid = str(article.id) if article.id is not None else ""
            c = counts.get(code, [0, 0])
            inventory[code] = MdbInventoryEntry(
                code=code,
                base_length=len(code),
                short_text=article.name or "",
                description=article.description or "",
                code_scheme_id=str(schemes.get(aid, "") or schemes.get(code, "") or ""),
                class_ids=[str(x) for x in (classes.get(aid) or classes.get(code) or [])],
                b_conditions=list(conds.get(code, [])),
                price_record_count=c[0],
                b_price_record_count=c[1],
            )
        return inventory

    # -- build (worker-safe; registers nothing) -------------------------------
    def build(
        self, mdb: Snapshot, *, reporter=None, family_name: str = "",
        maintenance_scope: bool = False,
    ) -> EnrichmentOutcome:
        """Retrieve the PDM records for ``mdb``'s articles and build the PDM snapshot.

        Never raises for PDM failures (they are recorded); only cancellation propagates.
        """
        recon = MdbPdmReconciliation(mdb_name=family_name)
        recon.inventory = self.extract_inventory(mdb)
        recon.articles = {
            code: ArticleReconciliation(code=code, mdb_base_length=e.base_length)
            for code, e in recon.inventory.items()
        }
        if not recon.inventory:
            recon.state, recon.message = STATE_SKIPPED, "The MDB has no article inventory."
            return EnrichmentOutcome(recon)

        previous_source = self.context.snapshot_source
        try:
            return self._build(recon, mdb, reporter, family_name, maintenance_scope)
        finally:
            # Headless callers (no cancellation token) let the family builder activate its
            # snapshot in the manager; put the user's selected source back.
            if current_token() is None:
                self.context.activate_snapshot_source(previous_source)

    def _advance(self, reporter, text: str) -> None:
        if reporter is not None:
            reporter.advance(text)

    def _fail(self, recon, state, message, status=NOT_CHECKED, only=None):
        recon.state, recon.message, recon.error = state, message, message
        for a in recon.articles.values():
            if only is not None and a.code not in only:
                continue
            if a.status in (MATCHED, BASE_LENGTH_MISMATCH, IDENTITY_UNRESOLVED, NOT_CHECKED):
                a.status, a.reason = status, message
        return recon

    def _build(self, recon, mdb, reporter, family_name, maintenance_scope):
        pdm = self.context.pdm_service
        repo = pdm.repository
        codes = list(recon.inventory)

        # 1. PDM items behind the MDB base articles (read-only, one connection).
        self._advance(reporter, "Finding MDB articles in PDM...")
        conn = None
        try:
            conn = repo.get_connection()
            item_rows = repo.fetch_items_by_code_prefixes(codes, connection=conn)
            by_cat = sorted({
                row.ProductCategoryId for row in item_rows
                if getattr(row, "ProductCategoryId", None) is not None
            }, key=str)
            master_rows = repo.fetch_category_master_notes(by_cat, connection=conn) if by_cat else []
        except OperationCancelled:
            raise
        except Exception as error:  # noqa: BLE001 - PDM failure must never break the MDB import
            return EnrichmentOutcome(self._fail(
                recon, STATE_FAILED, f"PDM could not be queried: {error}"))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

        # 2. Assign each PDM item to an MDB base article (longest MDB code that prefixes it).
        self._advance(reporter, "Resolving article identities...")
        by_fold = {c.casefold(): c for c in codes}
        lengths = sorted({len(c) for c in codes}, reverse=True)
        master_len: dict[str, int] = {}
        for row in master_rows:
            n = parse_master_prefix_length(getattr(row, "Notes", None))
            if n is not None:
                master_len[str(row.ProductCategoryId)] = n
        item_info: dict[str, object] = {}
        owner_of: dict[str, str] = {}
        for row in item_rows:
            item = str(row.Item or "").strip()
            if not item or item in owner_of:
                continue
            owner = next((by_fold[item[:n].casefold()] for n in lengths
                          if n <= len(item) and item[:n].casefold() in by_fold), None)
            if owner is None:
                continue
            owner_of[item] = owner
            item_info[item] = row
        notes = {i: getattr(r, "Notes", None) for i, r in item_info.items()}
        fallback = {
            i: master_len.get(str(getattr(r, "ProductCategoryId", None)))
            for i, r in item_info.items()
        }

        product_ids_of: dict[str, set[str]] = {}
        for item, owner in owner_of.items():
            art = recon.articles[owner]
            art.items.append(item)
            pid = str(getattr(item_info[item], "ProductId", ""))
            if pid and pid not in art.product_ids:
                art.product_ids.append(pid)
            product_ids_of.setdefault(owner, set()).add(pid)
            ident = resolve_article_identity(
                item, notes, owner, fallback,
                mdb_prefix_by_item={item: len(owner)},
            )
            if not ident.resolved:
                art.unresolved_items.append(f"{item}: {ident.reason}")
                continue
            if ident.source == SOURCE_NOTES:
                art.via_notes += 1
            elif ident.source == SOURCE_FALLBACK:
                art.via_master_fallback += 1
            elif ident.source == SOURCE_MDB_PREFIX:
                art.via_mdb_prefix += 1
            length = len(ident.base_article)
            if length not in art.pdm_base_lengths:
                art.pdm_base_lengths.append(length)

        for art in recon.articles.values():
            art.items.sort()
            if not art.items:
                art.status = MISSING_IN_PDM
                art.reason = "No active PDM item (Status < 2) starts with this base article code."
            elif any(n != art.mdb_base_length for n in art.pdm_base_lengths):
                bad = [i for i in art.items if i not in {u.split(":", 1)[0] for u in art.unresolved_items}]
                art.status = BASE_LENGTH_MISMATCH
                art.reason = _MISMATCH_NOTE.format(
                    pdm=sorted(art.pdm_base_lengths), mdb=art.mdb_base_length,
                    items=", ".join(bad[:5]))
            elif art.unresolved_items:
                art.status = IDENTITY_UNRESOLVED
                art.reason = "; ".join(art.unresolved_items[:3])
            else:
                art.status = MATCHED
                art.reason = (
                    f"{len(art.items)} full item(s); identity from PDM Notes "
                    f"({art.via_notes}) / master-item fallback ({art.via_master_fallback}) "
                    f"/ MDB article prefix ({art.via_mdb_prefix})"
                )

        wanted_pids = sorted({p for a in recon.articles.values() for p in a.product_ids})
        recon.product_ids = wanted_pids
        if not wanted_pids:
            recon.state = STATE_EMPTY
            recon.message = "PDM holds none of the MDB's articles; no PDM snapshot was built."
            return EnrichmentOutcome(recon)

        # 3. Resolve candidate Product IDs once, then select the highest
        # lead-time product independently for each MDB base article.
        self._advance(reporter, "Selecting highest-lead-time PDM products...")
        candidate_ids = sorted({p for a in recon.articles.values() for p in a.product_ids})
        products_by_id, missing = self._resolve_products(pdm, candidate_ids, item_info)
        selected_products: dict[str, Product] = {}
        for article in recon.articles.values():
            candidates = [
                placement
                for pid in article.product_ids
                for placement in products_by_id.get(pid, [])
            ]
            if not candidates:
                continue

            # Keep catalogue placements intact until the article-level decision.
            # A ProductId can be present in multiple catalogues; collapsing it
            # earlier can hide the article's true highest-lead-time catalogue.
            highest_rank = max(
                self._lead_time_rank(getattr(p, "lead_time", 0))
                for p in candidates
            )
            article_products = [
                p for p in candidates
                if self._lead_time_rank(getattr(p, "lead_time", 0)) == highest_rank
            ]
            for product in article_products:
                pid = str(product.id)
                catalogue_id = str(getattr(product, "catalogue_id", "") or "")
                current = selected_products.get(pid)
                if (
                    current is None
                    or self._lead_time_rank(getattr(product, "lead_time", 0))
                    > self._lead_time_rank(getattr(current, "lead_time", 0))
                ):
                    selected_products[pid] = product

            selected_catalogues = sorted({
                str(getattr(p, "catalogue_id", "") or "")
                for p in article_products
            })
            article.selected_product_id = str(article_products[0].id)
            article.reason += (
                f"; selected {len(article_products)} ProductId/catalogue placement(s) "
                f"at highest lead time {getattr(article_products[0], 'lead_time', 0)} days "
                f"(catalogue(s): {', '.join(selected_catalogues)})"
            )
        products = list(selected_products.values())
        recon.product_ids = sorted({str(p.id) for p in products if p.id})
        if missing:
            for article in recon.articles.values():
                if article.product_ids and not any(pid in products_by_id for pid in article.product_ids):
                    article.status = FETCH_FAILED
                    article.reason = f"None of the PDM products {article.product_ids} could be loaded"
        if not products:
            return EnrichmentOutcome(self._fail(
                recon, STATE_FAILED, "No PDM product could be located for the MDB articles.",
                status=FETCH_FAILED))

        # 4. The normal PDM snapshot builder.
        name = f"MDB {family_name or 'workspace'}".strip()
        try:
            result = pdm.load_family_articles(products, name, reporter=reporter)
            if result.ok and result.snapshot is not None:
                result = pdm.load_family_details(result.snapshot, products, name, reporter=reporter)
            ok, detail = result.ok and result.snapshot is not None, result.message
        except OperationCancelled:
            raise
        except Exception as error:  # noqa: BLE001 - a PDM read failure must not escape the worker
            result, ok, detail = None, False, str(error)
        if not ok:
            return EnrichmentOutcome(self._fail(
                recon, STATE_FAILED, f"PDM snapshot could not be built: {detail}",
                status=FETCH_FAILED, only={c for c, a in recon.articles.items() if a.items}))
        snapshot = result.snapshot

        # 5. Same post-load steps as a normal family load.
        try:
            if maintenance_scope:
                from services.maintenance_alignment_service import MaintenanceAlignmentService
                MaintenanceAlignmentService(self.context).prepare_pdm_scope(snapshot, mdb)
            self._advance(reporter, "Initializing Engineering")
            self.context.engineering_initialization_service.initialize(snapshot)
            self.context.engineering_reduction_service.prewarm_article_set_validation(snapshot)
        except OperationCancelled:
            raise
        except Exception as error:  # noqa: BLE001
            return EnrichmentOutcome(self._fail(
                recon, STATE_FAILED, f"PDM snapshot post-processing failed: {error}",
                status=FETCH_FAILED, only={c for c, a in recon.articles.items() if a.items}))

        # 6. Verify the snapshot really holds what was retrieved.
        built = {str(a.code).strip().casefold() for a in snapshot.articles if a.code}
        for art in recon.articles.values():
            art.retrieved_items = sum(1 for i in art.items if i.casefold() in built)
            if art.items and art.retrieved_items < len(art.items) and art.status != FETCH_FAILED:
                art.status = FETCH_FAILED
                art.reason = (f"{len(art.items) - art.retrieved_items} of {len(art.items)} PDM item(s) "
                              "are not in the built snapshot")
        incomplete = recon.count_status(FETCH_FAILED) + recon.count_status(NOT_CHECKED)
        recon.snapshot_id = str(snapshot.id or "")
        if incomplete:
            recon.state = STATE_PARTIAL
            recon.message = (f"PDM retrieval incomplete: {incomplete} article(s) failed; "
                             "no PDM snapshot was published. Use Refresh PDM to retry.")
            return EnrichmentOutcome(recon, None, products)
        recon.state = STATE_COMPLETE
        recon.message = recon.status_line()
        return EnrichmentOutcome(recon, snapshot, products)

    def _resolve_products(self, pdm, product_ids, item_info) -> tuple[dict[str, list[Product]], list[str]]:
        """Resolve all catalogue placements for each candidate ProductId.

        Do not collapse to one catalogue per ProductId here: the correct
        highest-lead-time catalogue is chosen later, per MDB base article.
        """
        wanted = list(dict.fromkeys(str(pid) for pid in product_ids if pid))
        if not wanted:
            return {}, []
        bulk_lookup = getattr(pdm, "get_products_by_ids_highest_lead_time", None)
        if bulk_lookup is None:
            # Compatibility for lightweight test doubles.
            rows = []
            for pid in wanted:
                product_codes = {
                    str(getattr(item_row, "ProductCode", "") or "").strip()
                    for item_row in item_info.values()
                    if str(getattr(item_row, "ProductId", "") or "") == pid
                    and str(getattr(item_row, "ProductCode", "") or "").strip()
                }
                for product_code in product_codes:
                    try:
                        rows.extend(pdm.search_products_by_code(product_code, limit=50))
                    except OperationCancelled:
                        raise
                    except Exception:  # noqa: BLE001
                        pass
                if any(str(getattr(p, "id", "")) == pid for p in rows):
                    continue
                for item_code, item_row in item_info.items():
                    if str(getattr(item_row, "ProductId", "") or "") != pid:
                        continue
                    try:
                        rows.extend(pdm.search_products_by_article(item_code, limit=50))
                    except OperationCancelled:
                        raise
                    except Exception:  # noqa: BLE001
                        pass
            products = rows
        else:
            products = bulk_lookup(wanted)

        by_id: dict[str, list[Product]] = {}
        seen: set[tuple[str, str]] = set()
        for product in products:
            pid = str(getattr(product, "id", "") or "")
            if not pid or pid not in wanted:
                continue
            catalogue_id = str(getattr(product, "catalogue_id", "") or "")
            key = (pid, catalogue_id)
            if key in seen:
                continue
            seen.add(key)
            by_id.setdefault(pid, []).append(product)
        return by_id, [pid for pid in wanted if pid not in by_id]

    @staticmethod
    def _lead_time_rank(value: object) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            import re
            match = re.search(r"\d+(?:\.\d+)?", str(value or ""))
            return float(match.group(0)) if match else 0.0

    # -- publish (GUI thread) --------------------------------------------------
    def publish(self, outcome: EnrichmentOutcome) -> bool:
        """Register the reconciliation and, only if complete, the PDM snapshot."""
        ctx = self.context
        recon = outcome.reconciliation
        if outcome.publishable:
            ctx.register_pdm_snapshot(outcome.snapshot)
            ctx.set_product_registry(outcome.products)
            recon.published = True
        ctx.register_mdb_pdm_reconciliation(recon, outcome.snapshot if recon.published else None)
        return recon.published

    def can_auto_populate(self) -> tuple[bool, str]:
        """Auto-populate never replaces a PDM snapshot the user loaded themselves."""
        ctx = self.context
        existing = ctx.pdm_snapshot
        if existing is not None and existing is not ctx.mdb_pdm_snapshot:
            return False, ("A PDM product is already loaded; it was kept. "
                           "Use Refresh PDM to replace it with the MDB's PDM records.")
        return True, ""
