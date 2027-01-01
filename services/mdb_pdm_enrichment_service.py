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

import dataclasses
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

# Snapshot dict fields merged key-by-key when recovered records join a snapshot.
_UNION_MAPS = (
    "article_property_value_ids", "product_property_value_ids", "product_option_value_ids",
    "article_components", "article_varcond_terms", "option_increments",
    "attribute_option_dependencies", "option_option_dependencies", "attribute_range",
    "value_range", "component_head_attrs", "attribute_category", "product_range",
    "product_order_code_format", "article_prefix_length",
)
_SORTED_UNION_MAPS = ("attribute_range", "value_range")

_MISMATCH_NOTE = "PDM base length {pdm} differs from MDB base length {mdb} ({items})"

# Product IDs can become visible in the item-prefix query before the product
# registry/search endpoint is ready to return their catalogue metadata. Give
# those IDs a short, bounded settling window before reporting them as failed.


@dataclass
class RecoveryOutcome:
    """Result of :meth:`MdbPdmEnrichmentService.recover_article` (worker-safe)."""

    code: str
    reconciliation: MdbPdmReconciliation
    ok: bool
    message: str
    #: The merged snapshot (a copy of the working snapshot plus the recovered records);
    #: ``None`` when nothing could be retrieved - the existing snapshot is then untouched.
    snapshot: Snapshot | None = None
    products: list[Product] = field(default_factory=list)


@dataclass
class EnrichmentOutcome:
    """Result of :meth:`MdbPdmEnrichmentService.build` (worker-safe, nothing registered)."""

    reconciliation: MdbPdmReconciliation
    snapshot: Snapshot | None = None
    products: list[Product] = field(default_factory=list)

    @property
    def publishable(self) -> bool:
        # Snapshot availability is separate from completeness: every retrieved record is
        # shown in the PDM tab even while some articles are still incomplete.
        return self.snapshot is not None and bool(self.snapshot.articles)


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

    def _assign_items(self, recon, codes, item_rows, master_rows, only=None) -> dict:
        """Assign PDM item rows to MDB base articles and classify each article.

        ``codes`` is every MDB base code (longest prefix wins). ``only`` limits the
        articles that are populated/classified (manual recovery of one article).
        Returns ``{item: row}`` for the assigned items.
        """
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
            if owner is None or (only is not None and owner not in only):
                continue
            if str(getattr(row, "ProductStatus", "") or "") == "2":
                # An active item of a deleted product can never be loaded (the product is
                # not in any catalogue): report it as unavailable instead of expecting it.
                recon.articles[owner].unavailable_items.append(
                    f"{item}: Product {getattr(row, 'ProductId', '')} is deleted in PDM")
                owner_of.setdefault(item, "")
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
            if not owner:
                continue
            art = recon.articles[owner]
            art.items.append(item)
            pid = str(getattr(item_info[item], "ProductId", ""))
            art.item_products[item] = pid
            art.item_ids[item] = str(getattr(item_info[item], "ItemId", ""))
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
            if only is not None and art.code not in only:
                continue
            art.items.sort()
            if not art.items:
                art.status = MISSING_IN_PDM
                art.reason = (
                    "No available PDM item: " + "; ".join(art.unavailable_items[:3])
                    if art.unavailable_items else
                    "No active PDM item (Status < 2) starts with this base article code.")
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

            if art.items and art.unavailable_items:
                art.reason += self._unavailable_note(art)
        return item_info

    @staticmethod
    def _unavailable_note(art) -> str:
        return (f"; {len(art.unavailable_items)} item(s) unavailable and not expected: "
                + "; ".join(art.unavailable_items[:3])
                + (" ..." if len(art.unavailable_items) > 3 else ""))

    def _select_products(self, articles, products_by_id, coverage=None) -> dict[str, Product]:
        """Choose ONE catalogue per article family, then take every Product ID from it.

        A family's catalogue is *valid* when it places all of the article's Product IDs
        and (when item coverage is known) lists all of its catalogued items. The valid
        catalogue with the highest lead time wins; if none is valid, the best-covering
        one does. A Product ID the chosen catalogue does not place keeps its own
        highest-lead placement so that none of the family's items are left behind.
        """
        selected: dict[str, Product] = {}

        def cat_of(p) -> str:
            return str(getattr(p, "catalogue_id", "") or "")

        def lead_of(p) -> float:
            return self._lead_time_rank(getattr(p, "lead_time", 0))

        for article in articles:
            placed = {pid: products_by_id[pid] for pid in article.product_ids
                      if products_by_id.get(pid)}
            if not placed:
                continue
            by_cat: dict[str, dict[str, Product]] = {}
            for pid, placements in placed.items():
                for placement in placements:
                    by_cat.setdefault(cat_of(placement), {})[pid] = placement
            expected: set[str] = set()
            if coverage:
                known = set().union(*(coverage.get(c, set()) for c in by_cat))
                expected = {iid for item, iid in article.item_ids.items()
                            if article.item_products.get(item) in placed and iid in known}

            def rank(cat: str):
                prods = by_cat[cat]
                lead = max(lead_of(p) for p in prods.values())
                items = len(expected & coverage.get(cat, set())) if coverage else 0
                valid = len(prods) == len(placed) and items == len(expected)
                return (valid, lead if valid else 0, items, len(prods), lead, cat)

            chosen = max(by_cat, key=rank)
            family = dict(by_cat[chosen])
            fallback = []
            for pid, placements in placed.items():
                if pid not in family:
                    family[pid] = max(placements, key=lead_of)
                    fallback.append(pid)
            for pid, product in family.items():
                current = selected.get(pid)
                if current is None or lead_of(product) > lead_of(current):
                    selected[pid] = product
            lead = max(lead_of(p) for p in by_cat[chosen].values())
            article.selected_product_id = str(next(iter(by_cat[chosen].values())).id)
            article.reason += (
                f"; catalogue {chosen} selected for the article family at lead time "
                f"{lead:g} days ({len(by_cat[chosen])} of {len(placed)} Product ID(s) placed there)"
                + (f"; Product ID(s) {', '.join(fallback)} loaded from their own catalogue"
                   if fallback else ""))
        return selected

    def _drop_unplaced(self, art, products_by_id) -> None:
        """Items of Product IDs with no active placement in the region are unavailable."""
        for pid in [p for p in art.product_ids if p not in products_by_id]:
            for item in [i for i in art.items if art.item_products.get(i) == pid]:
                art.items.remove(item)
                art.unavailable_items.append(
                    f"{item}: Product {pid} has no active catalogue placement in the configured region")
            art.product_ids.remove(pid)
        if not art.items:
            art.status = MISSING_IN_PDM
            art.reason = "No available PDM item: " + "; ".join(art.unavailable_items[:3])
        elif art.unavailable_items and "unavailable and not expected" not in art.reason:
            art.reason += self._unavailable_note(art)

    def _plan_products(self, pdm, articles, item_info) -> dict[str, Product]:
        """Resolve every catalogue placement first, then pick each family's catalogue."""
        articles = list(articles)
        wanted = sorted({p for a in articles for p in a.product_ids})
        products_by_id, _missing = self._resolve_products(pdm, wanted, item_info)
        for art in articles:
            self._drop_unplaced(art, products_by_id)
        coverage = None
        lookup = getattr(pdm, "get_catalogue_item_coverage", None)
        if lookup is not None and products_by_id:
            try:
                coverage = lookup(sorted(products_by_id)) or None
            except OperationCancelled:
                raise
            except Exception:  # noqa: BLE001 - item coverage only refines the choice
                coverage = None
        return self._select_products(articles, products_by_id, coverage)

    @staticmethod
    def _verify_article(art, built: set[str], bom_subs: set[str], loaded_pids: set[str]) -> None:
        """Count the article's expected items that the snapshot really holds."""
        missing = []
        present = 0
        for item in art.items:
            if item.casefold() in built:
                present += 1
            elif art.item_products.get(item) in loaded_pids and item.strip() in bom_subs:
                present += 1  # loaded, then kept out of the article list as a BOM component
            else:
                missing.append(item)
        art.retrieved_items = present
        if missing:
            art.status = FETCH_FAILED
            art.reason = (
                f"{len(missing)} of {len(art.items)} PDM item(s) were not retrieved: "
                + ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else ""))

    @staticmethod
    def _bom_sub_items(snapshot) -> set[str]:
        return {
            str(c.get("sub_item") or "").strip()
            for comps in (getattr(snapshot, "article_components", None) or {}).values()
            for c in comps or () if c.get("sub_item")
        }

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
        item_info = self._assign_items(recon, codes, item_rows, master_rows)

        wanted_pids = sorted({p for a in recon.articles.values() for p in a.product_ids})
        recon.product_ids = wanted_pids
        if not wanted_pids:
            recon.state = STATE_EMPTY
            recon.message = "PDM holds none of the MDB's articles; no PDM snapshot was built."
            return EnrichmentOutcome(recon)

        # 3. Resolve every catalogue placement first, then choose one catalogue per
        # article family (valid + highest lead time) and take all its Product IDs.
        self._advance(reporter, "Selecting highest-lead-time PDM catalogues...")
        selected_products = self._plan_products(pdm, recon.articles.values(), item_info)
        products = list(selected_products.values())
        recon.product_ids = sorted({str(p.id) for p in products if p.id})
        if not products:
            recon.state = STATE_EMPTY
            recon.message = ("No MDB article has an available PDM product (deleted, or no active "
                             "catalogue placement in the configured region); no PDM snapshot was built.")
            return EnrichmentOutcome(recon)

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

        # 6. Verify the snapshot really holds every expected item of every family.
        built = {str(a.code).strip().casefold() for a in snapshot.articles if a.code}
        bom_subs, loaded = self._bom_sub_items(snapshot), {str(p.id) for p in products}
        for art in recon.articles.values():
            if art.items:
                self._verify_article(art, built, bom_subs, loaded)
        incomplete = len(recon.incomplete_articles())
        recon.snapshot_id = str(snapshot.id or "")
        # Kept so a failed article can be recovered individually from the PDM Report
        # (merged into this snapshot) without reloading the others.
        recon.working_snapshot, recon.working_products = snapshot, list(products)
        if incomplete:
            recon.state = STATE_PARTIAL
            recon.message = recon.status_line() + (
                ". The other records were retrieved; use Load from PDM in the PDM "
                "Report to recover the rest, or Refresh PDM to retry all.")
            return EnrichmentOutcome(recon, snapshot, products)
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

    # -- manual recovery of one article (PDM Report -> Load from PDM) ---------------
    def recover_article(
        self, recon: MdbPdmReconciliation, code: str, mdb: Snapshot, *, reporter=None,
        family_name: str = "", maintenance_scope: bool = False,
    ) -> RecoveryOutcome:
        """Retrieve the PDM records for ONE MDB article and merge them into the snapshot.

        Worker-safe: reads PDM (never writes), merges into a *copy* of the held snapshot
        and updates only ``recon``'s record for ``code`` (plus the run state). The existing
        snapshot's articles are kept as they are; the other MDB articles are not reloaded.
        A failure is recorded on the article and returned, never raised (only cancellation
        propagates); the article can be retried.
        """
        if code not in recon.articles:
            return RecoveryOutcome(code, recon, False, f"{code} is not an article of this MDB.")
        previous_source = self.context.snapshot_source
        try:
            return self._recover(recon, code, mdb, reporter, family_name, maintenance_scope)
        finally:
            if current_token() is None:
                self.context.activate_snapshot_source(previous_source)

    @staticmethod
    def _recovery_failed(recon, art, message: str) -> RecoveryOutcome:
        art.status, art.reason = FETCH_FAILED, message
        return RecoveryOutcome(art.code, recon, False, message)

    def _recover(self, recon, code, mdb, reporter, family_name, maintenance_scope):
        pdm = self.context.pdm_service
        repo = pdm.repository
        art = recon.articles[code]

        # 1. This article's PDM items (one read-only query for this code only).
        self._advance(reporter, f"Locating {code} in PDM...")
        conn = None
        try:
            conn = repo.get_connection()
            item_rows = repo.fetch_items_by_code_prefixes([code], connection=conn)
            cats = sorted({r.ProductCategoryId for r in item_rows
                           if getattr(r, "ProductCategoryId", None) is not None}, key=str)
            master_rows = repo.fetch_category_master_notes(cats, connection=conn) if cats else []
        except OperationCancelled:
            raise
        except Exception as error:  # noqa: BLE001 - reported on the article
            return self._recovery_failed(recon, art, f"PDM could not be queried: {error}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
        art.items, art.product_ids, art.unresolved_items = [], [], []
        art.unavailable_items, art.item_products, art.item_ids = [], {}, {}
        art.pdm_base_lengths, art.retrieved_items = [], 0
        art.via_notes = art.via_master_fallback = art.via_mdb_prefix = 0
        art.selected_product_id = ""
        self._advance(reporter, "Resolving article identity...")
        item_info = self._assign_items(
            recon, list(recon.inventory), item_rows, master_rows, only={code})
        if not art.items:
            return RecoveryOutcome(code, recon, False, art.reason)

        # 2. Every catalogue placement first; then the family's valid highest-lead catalogue.
        self._advance(reporter, "Selecting highest-lead-time catalogue...")
        products = list(self._plan_products(pdm, [art], item_info).values())
        if not art.items:
            return RecoveryOutcome(code, recon, False, art.reason)
        if not products:
            return self._recovery_failed(
                recon, art, f"None of the PDM products {art.product_ids} could be loaded")

        # 3. The normal PDM snapshot builder, for this article's products only.
        sub_name = f"MDB {family_name or 'workspace'} recovery {code}".strip()
        try:
            result = pdm.load_family_articles(products, sub_name, reporter=reporter)
            if result.ok and result.snapshot is not None:
                result = pdm.load_family_details(result.snapshot, products, sub_name, reporter=reporter)
            ok, detail = result.ok and result.snapshot is not None, result.message
        except OperationCancelled:
            raise
        except Exception as error:  # noqa: BLE001
            result, ok, detail = None, False, str(error)
        if not ok:
            return self._recovery_failed(recon, art, f"PDM records could not be retrieved: {detail}")
        recovered = result.snapshot

        # 4. Merge into a copy of the existing snapshot; successfully loaded articles stay.
        self._advance(reporter, "Merging into PDM snapshot...")
        base = recon.working_snapshot
        try:
            if base is None:
                merged = recovered
                merged_products = list(products)
            else:
                merged = self._copy_snapshot(base)
                self._merge_snapshot(merged, recovered)
                merged_products = self._merge_products(recon.working_products, products)
            self._post_process_merged(merged, mdb, maintenance_scope, fresh=base is None)
        except OperationCancelled:
            raise
        except Exception as error:  # noqa: BLE001 - the existing snapshot is untouched
            return self._recovery_failed(recon, art, f"Retrieved records could not be merged: {error}")

        # 5. Report from what the merged snapshot really holds.
        built = {str(a.code).strip().casefold() for a in merged.articles if a.code}
        bom_subs, loaded = self._bom_sub_items(merged), {str(p.id) for p in merged_products}
        for other in recon.articles.values():
            if other is art:
                continue
            other.retrieved_items = sum(
                1 for i in other.items if i.casefold() in built or (
                    other.item_products.get(i) in loaded and i.strip() in bom_subs))
        self._verify_article(art, built, bom_subs, loaded)
        missing = len(art.items) - art.retrieved_items
        if missing and base is not None and len(merged.articles) == len(base.articles):
            return RecoveryOutcome(code, recon, False, art.reason)  # nothing new: snapshot untouched
        recon.working_snapshot, recon.working_products = merged, merged_products
        recon.product_ids = sorted({str(p.id) for p in merged_products if p.id})
        recon.snapshot_id = str(merged.id or "")
        incomplete = len(recon.incomplete_articles())
        if incomplete:
            recon.state = STATE_PARTIAL
            recon.message = recon.status_line() + (
                ". The other records were retrieved; use Load from PDM in the PDM "
                "Report to recover the rest, or Refresh PDM to retry all.")
        else:
            recon.state = STATE_COMPLETE
            recon.message = recon.status_line()
        message = (f"{code}: retrieved {art.retrieved_items} of {len(art.items)} item(s)."
                   if missing else f"{code}: retrieved {art.retrieved_items} item(s).")
        return RecoveryOutcome(code, recon, not missing, message, merged, merged_products)

    @staticmethod
    def _copy_snapshot(base: Snapshot) -> Snapshot:
        """Shallow copy: fresh containers, the same article/property/option objects."""
        clone = dataclasses.replace(base)
        for f in dataclasses.fields(clone):
            value = getattr(clone, f.name)
            if isinstance(value, list):
                setattr(clone, f.name, list(value))
            elif isinstance(value, dict):
                setattr(clone, f.name, {
                    k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
                    for k, v in value.items()})
        return clone

    @staticmethod
    def _merge_snapshot(target: Snapshot, source: Snapshot) -> None:
        """Add ``source``'s records to ``target``; anything already in ``target`` is kept."""
        have = {str(a.id) for a in target.articles}
        target.articles.extend(a for a in source.articles if str(a.id) not in have)
        for attr, flat in (("properties", "property_values"), ("options", "option_values")):
            members = getattr(target, attr)
            by_id = {str(x.id): x for x in members}
            flat_list = getattr(target, flat)
            flat_ids = {str(v.id) for v in flat_list}
            for item in getattr(source, attr):
                existing = by_id.get(str(item.id))
                if existing is None:
                    members.append(item)
                    by_id[str(item.id)] = item
                    continue
                known = {str(v.id) for v in existing.values}
                added = [v for v in item.values if str(v.id) not in known]
                existing.values.extend(added)
                if added:
                    existing.values.sort(
                        key=lambda v: (v.display_order is None, v.display_order or 0))
            for value in getattr(source, flat):
                if str(value.id) not in flat_ids:
                    flat_list.append(value)
                    flat_ids.add(str(value.id))
        for name in _UNION_MAPS:
            dst, src = getattr(target, name), getattr(source, name)
            for key, value in src.items():
                current = dst.get(key)
                if current is None:
                    dst[key] = list(value) if isinstance(value, list) else value
                elif isinstance(current, list) and isinstance(value, list):
                    current.extend(v for v in value if v not in current)
            if name in _SORTED_UNION_MAPS:
                for key, value in dst.items():
                    if isinstance(value, list) and all(isinstance(v, str) for v in value):
                        dst[key] = sorted(value)

    @staticmethod
    def _merge_products(existing: list[Product], recovered: list[Product]) -> list[Product]:
        merged = list(existing)
        by_id = {str(p.id): p for p in merged}
        for product in recovered:
            current = by_id.get(str(product.id))
            if current is None:
                merged.append(product)
                by_id[str(product.id)] = product
                continue
            known = {str(a.id) for a in (current.articles or [])}
            current.articles = list(current.articles or []) + [
                a for a in (product.articles or []) if str(a.id) not in known]
        return merged

    def _post_process_merged(self, merged, mdb, maintenance_scope, fresh: bool) -> None:
        ctx = self.context
        if not fresh:
            ctx.engineering_reduction_service.materialize_article_sets(merged)
            ctx.engineering_class_service.commit_config_codes(merged)
        if maintenance_scope:
            from services.maintenance_alignment_service import MaintenanceAlignmentService
            original = getattr(merged, "base_length_overrides_original", None)
            if original is not None:  # put back the pre-scope lengths before re-scoping
                merged.base_length_overrides = dict(original)
                merged.base_length_overrides_original = None
            MaintenanceAlignmentService(ctx).prepare_pdm_scope(merged, mdb)
        if fresh:
            ctx.engineering_initialization_service.initialize(merged)
        else:
            ctx.engineering_initialization_service.sync(merged)
        ctx.engineering_reduction_service.prewarm_article_set_validation(merged)

    # -- publish (GUI thread) --------------------------------------------------
    def publish(self, outcome: EnrichmentOutcome) -> bool:
        """Register the reconciliation and, only if complete, the PDM snapshot."""
        ctx = self.context
        recon = outcome.reconciliation
        if outcome.publishable:
            # First, so that linking the snapshot already knows which items are which article.
            ctx.register_mdb_pdm_reconciliation(recon)
            ctx.register_pdm_snapshot(outcome.snapshot)
            ctx.set_product_registry(outcome.products)
            recon.published = True
        ctx.register_mdb_pdm_reconciliation(recon, outcome.snapshot if recon.published else None)
        return recon.published

    def publish_recovery(self, outcome: RecoveryOutcome) -> bool:
        """Register the updated reconciliation and publish the merged snapshot.

        The merged snapshot keeps every record already published and adds the recovered
        ones, whether or not the run is complete yet.

        Never replaces a PDM snapshot the user loaded themselves. Returns whether the
        merged snapshot became the PDM snapshot.
        """
        ctx = self.context
        recon = outcome.reconciliation
        if outcome.snapshot is None:
            return False
        ours = ctx.mdb_pdm_snapshot
        if ctx.pdm_snapshot is None or ours is not None:
            ctx.register_pdm_snapshot(outcome.snapshot)
            ctx.set_product_registry(outcome.products)
            recon.published = True
            ctx.register_mdb_pdm_reconciliation(recon, outcome.snapshot)
            return True
        ctx.register_mdb_pdm_reconciliation(recon, ours)
        return False

    def can_auto_populate(self) -> tuple[bool, str]:
        """Auto-populate never replaces a PDM snapshot the user loaded themselves."""
        ctx = self.context
        existing = ctx.pdm_snapshot
        if existing is not None and existing is not ctx.mdb_pdm_snapshot:
            return False, ("A PDM product is already loaded; it was kept. "
                           "Use Refresh PDM to replace it with the MDB's PDM records.")
        return True, ""
