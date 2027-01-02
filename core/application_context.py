"""Central application context.

Owns shared application state (config + active project) and lazily provides
service instances. Acts as a lightweight dependency-injection container so
future phases can resolve services through a single entry point.

Phase 2: wiring only - services contain no implementation yet.
"""
from __future__ import annotations

import copy
from typing import TYPE_CHECKING, TypeVar
from uuid import uuid4

from core.activity import ActivityService
from core.config import AppConfig
from core.events import EventBus
from core.snapshot_manager import SnapshotManager
from models.project import Project
from models.snapshot import Snapshot
from models.maintenance_snapshot import MaintenanceSnapshot
from services.article_service import ArticleService
from services.obx_service import OBXService
from services.mdb_export_session_service import MdbExportSessionService
from services.mdb_service import MDBService
from services.xocd_export_service import XocdExportService
from services.xocd_svn_service import XocdSvnService
from services.ocd_export_service import OcdExportService
from services.shared_full_export_service import SharedFullExportService
from services.price_update_service import PriceUpdateService
from services.version_update_service import VersionUpdateService
from services.sif_validation_service import SifValidationService  # CET SIF (disconnectable)
from services.obx_validation_service import ObxValidationService
from services.article_mdb_export_service import ArticleMdbExportService
from services.workflow_mdb_export_service import WorkflowMdbExportService
from services.mdb_export_foundation_service import MdbExportFoundationService
from services.article_obx.article_obx_service import ArticleObxService
from services.article_obx.article_permutation_service import ArticlePermutationService
from services.pip_service import PipService
from services.price_list_service import PriceListService
from services.mdb_pdm_enrichment_service import MdbPdmEnrichmentService
from services.mdb_reconcile_service import MdbReconcileService
from services.mdb_reverse_engineering_service import MdbReverseEngineeringService
from services.pdm_mdb_parity_service import PdmMdbParityService
from services.maintenance_repository_link_service import MaintenanceRepositoryLinkService
from services.distribution_region_service import DistributionRegionService
from services.metatype.metatype_repository_service import MetatypeRepositoryService
from services.metatype.metatype_relationship_service import MetatypeRelationshipService
from services.metatype.metatype_table_loader_service import MetatypeTableLoaderService
from services.metatype.metatype_series_service import MetatypeSeriesService
from services.metatype.metatype_pattern_service import MetatypePatternService
from services.metatype.metatype_creation_service import MetatypeCreationService
from services.metatype.metatype_article_service import MetatypeArticleService
from services.option_service import OptionService
from services.option_value_service import OptionValueService
from services.pdm_service import PDMService
from services.product_profile_service import ProductProfileService
from services.project_service import ProjectService
from services.property_service import PropertyService
from services.property_value_service import PropertyValueService
from services.snapshot_service import SnapshotService
from services.validation_service import ValidationService
from services.engineering.engineering_initialization_service import EngineeringInitializationService
from services.engineering.engineering_family_service import EngineeringFamilyService
from services.engineering.engineering_member_service import EngineeringMemberService
from services.engineering.engineering_property_service import EngineeringPropertyService
from services.engineering.engineering_class_service import EngineeringClassService
from services.engineering.engineering_assignment_service import EngineeringAssignmentService
from services.engineering.engineering_reduction_service import EngineeringReductionService
from services.engineering.candidate_strategy_service import CandidateStrategyService
from services.engineering.pdm_family_reduction_service import PDMFamilyReductionService
from services.engineering.engineering_text_service import EngineeringTextService
from services.engineering.engineering_relation_service import EngineeringRelationService
from services.engineering.engineering_artbase_service import EngineeringArtbaseService
from services.engineering.engineering_value_table_service import EngineeringValueTableService
from services.engineering.engineering_relationship_service import EngineeringRelationshipService
from services.engineering.engineering_validation_service import EngineeringValidationService
from services.engineering.material_picking_service import MaterialPickingService
from services.engineering.engineering_generation_service import EngineeringGenerationRule, EngineeringGenerationService
from services.engineering.generation_rules import default_engineering_generation_rules
from services.engineering.engineering_repository import EngineeringRepository

if TYPE_CHECKING:
    from services.base_service import BaseService

TService = TypeVar("TService", bound="BaseService")


class ApplicationContext:
    """Shared services and application state container."""

    def __init__(self, config: AppConfig | None = None) -> None:
        self.config: AppConfig = config or AppConfig()
        #: Last verified (or failed) PDM connection check; ``None`` until one has run. See core.pdm_connection.
        self.pdm_connection_state = None
        #: Repository workspaces connected this session, by path (core.repository_workspace.WorkspaceInfo).
        self.repository_workspaces: dict[str, object] = {}
        self.project: Project = Project()
        self.snapshot_manager: SnapshotManager = SnapshotManager()
        self._pdm_snapshot: Snapshot | None = None
        self._mdb_import_snapshot: Snapshot | None = None
        # Mutable Product Studio working copy; the imported repository snapshot
        # remains the immutable baseline used for reconciliation and provenance.
        self._mdb_working_snapshot: Snapshot | None = None
        #: Bumped on every in-place change of the working copy so MDB views re-render.
        self._mdb_working_revision = 0
        #: Retrieval in progress / last failure of "Fetch PDM Data" (empty otherwise).
        self.pdm_fetch_status = ""
        self._mdb_working_saved_revision = 0
        self._mdb_export_snapshot: Snapshot | None = None
        self._qa_snapshot: Snapshot | None = None
        #: Reconciliation of the last MDB -> PDM retrieval, and the PDM snapshot it published.
        self._mdb_pdm_reconciliation = None
        self._mdb_pdm_snapshot: Snapshot | None = None
        self._maintenance_repository_info: dict | None = None
        self._maintenance_snapshot: MaintenanceSnapshot | None = None
        # UI-independent session state for long-running validation workflows.
        # Pages may be hidden during module navigation; the operation data must
        # remain available until the user explicitly replaces or clears it.
        self._workflow_sessions: dict[str, dict[str, object]] = {}
        self._snapshot_source: str = "pdm"
        self._product_names: dict[str, str] = {}
        self._event_bus: EventBus | None = None
        self._activity_service: ActivityService | None = None
        self._loading_engine: object | None = None
        self._services: dict[type, object] = {}
        self._engineering_repository: EngineeringRepository | None = None
        self._engineering_generation_rules: tuple[EngineeringGenerationRule, ...] = default_engineering_generation_rules()
        self._engineering_generation_service: EngineeringGenerationService | None = None
        self._service_factories: dict[type, type] = {
            ProjectService: ProjectService,
            SnapshotService: SnapshotService,
            PDMService: PDMService,
            MDBService: MDBService,
            MdbReverseEngineeringService: MdbReverseEngineeringService,
            PdmMdbParityService: PdmMdbParityService,
            MaintenanceRepositoryLinkService: MaintenanceRepositoryLinkService,
            MetatypeRepositoryService: MetatypeRepositoryService,
            MetatypeTableLoaderService: MetatypeTableLoaderService,
            MetatypeRelationshipService: MetatypeRelationshipService,
            MetatypeSeriesService: MetatypeSeriesService,
            MetatypePatternService: MetatypePatternService,
            MetatypeCreationService: MetatypeCreationService,
            MetatypeArticleService: MetatypeArticleService,
            ArticleService: ArticleService,
            PropertyService: PropertyService,
            PropertyValueService: PropertyValueService,
            OptionService: OptionService,
            OptionValueService: OptionValueService,
            ProductProfileService: ProductProfileService,
            ValidationService: ValidationService,
            EngineeringInitializationService: EngineeringInitializationService,
            EngineeringFamilyService: EngineeringFamilyService,
            EngineeringMemberService: EngineeringMemberService,
            EngineeringPropertyService: EngineeringPropertyService,
            EngineeringAssignmentService: EngineeringAssignmentService,
            EngineeringReductionService: EngineeringReductionService,
            CandidateStrategyService: CandidateStrategyService,
            PDMFamilyReductionService: PDMFamilyReductionService,
            EngineeringTextService: EngineeringTextService,
            EngineeringRelationService: EngineeringRelationService,
            EngineeringArtbaseService: EngineeringArtbaseService,
            EngineeringValueTableService: EngineeringValueTableService,
            EngineeringRelationshipService: EngineeringRelationshipService,
            EngineeringValidationService: EngineeringValidationService,
            MaterialPickingService: MaterialPickingService,
            ArticleObxService: ArticleObxService,
            ArticlePermutationService: ArticlePermutationService,
        }

    def get_service(self, service_type: type[TService]) -> TService:
        if service_type not in self._services:
            factory = self._service_factories.get(service_type, service_type)
            self._services[service_type] = factory(self)
        return self._services[service_type]  # type: ignore[return-value]

    def connect_repository_workspace(self, path: str):
        """Validate a repository workspace and load its manufacturer context from its data.

        The result is recorded by path whether or not it is reachable, so an unavailable workspace stays visible
        as unavailable; the configured path itself is never changed.
        """
        from core.repository_workspace import connect_workspace

        info = connect_workspace(path)
        self.repository_workspaces[str(path)] = info
        return info

    def workflow_session(self, name: str) -> dict[str, object]:
        """Return persistent UI-independent state for a long-running workflow."""
        return self._workflow_sessions.setdefault(name, {})

    def clear_workflow_session(self, name: str) -> None:
        """Explicitly discard persistent state for a workflow."""
        self._workflow_sessions.pop(name, None)

    def clear_cached_data(self) -> tuple[str, ...]:
        """Invalidate transient lookup caches shared by the application's workflows.

        This deliberately does not clear snapshots, workflow sessions, saved projects,
        or persisted family snapshots: those contain user/session data, not disposable
        lookup caches.
        """
        cleared: list[str] = []

        # MDB read results are shared by Articles, Class Creation, and export workflows.
        from services.mdb_read_cache import clear as clear_mdb_read_cache
        clear_mdb_read_cache()
        cleared.append("MDB read cache")

        # These memos are refresh-scoped, but a database/source switch can happen
        # while their owning pages remain alive.
        class_service = self._services.get(EngineeringClassService)
        invalidate_groups = getattr(class_service, "invalidate_base_groups_memo", None)
        if callable(invalidate_groups):
            invalidate_groups()
            cleared.append("Class Creation base-group memo")

        exporter = self._services.get(XocdExportService)
        invalidate_identities = getattr(exporter, "invalidate_identity_memo", None)
        if callable(invalidate_identities):
            invalidate_identities()
            cleared.append("XOCD base-identity memo")

        # Product names are derived from the active PDM source and must not leak
        # across database switches.
        self._product_names.clear()
        cleared.append("PDM product-name index")

        pdm_service = self._services.get(PDMService)
        clear_registry = getattr(pdm_service, "clear_registry_cache", None)
        if callable(clear_registry):
            clear_registry()
            cleared.append("PDM product registry")

        return tuple(cleared)

    @property
    def active_snapshot(self) -> Snapshot | None:
        return self.snapshot_manager.get_active_snapshot()

    @property
    def maintenance_snapshot(self) -> MaintenanceSnapshot | None:
        return self._maintenance_snapshot

    @property
    def maintenance_repository_info(self) -> dict | None:
        """Selected published repository identity used by Maintenance linking."""
        return self._maintenance_repository_info

    def register_maintenance_repository_info(self, info: dict | None) -> None:
        self._maintenance_repository_info = info

    def register_maintenance_snapshot(self, snapshot: MaintenanceSnapshot | None) -> None:
        self._maintenance_snapshot = snapshot

    @property
    def snapshot_source(self) -> str:
        return self._snapshot_source

    @property
    def pdm_snapshot(self) -> Snapshot | None:
        return self._pdm_snapshot

    @property
    def mdb_import_snapshot(self) -> Snapshot | None:
        return self._mdb_import_snapshot

    @property
    def mdb_working_snapshot(self) -> Snapshot | None:
        """Mutable Product Studio copy, kept separate from the imported MDB baseline."""
        return self._mdb_working_snapshot

    def prepare_mdb_working_snapshot(self, source: Snapshot | None = None) -> Snapshot:
        """Create an independent working copy from the imported MDB baseline."""
        source = source or self._mdb_import_snapshot
        if source is None:
            raise ValueError("An MDB Import Snapshot is required to prepare the working snapshot")
        snapshot = copy.deepcopy(source)
        snapshot.id = uuid4().hex
        # Keep the MDB source marker so existing MDB-aware services continue
        # to recognize the working copy; identity, not the marker, separates roles.
        snapshot.metadata.source = "MDB"
        self._keep_imported_texts(snapshot)
        self._mdb_working_snapshot = snapshot
        self._mdb_working_revision += 1
        self.mark_mdb_working_saved()
        return snapshot

    def restore_mdb_working_snapshot(self, snapshot: Snapshot) -> None:
        """Reinstate a saved working copy over the fresh one made from its baseline."""
        self._keep_imported_texts(snapshot)
        self._mdb_working_snapshot = snapshot
        self._mdb_working_revision += 1
        self.mark_mdb_working_saved()

    @staticmethod
    def _keep_imported_texts(snapshot: Snapshot) -> None:
        """MDB texts are named freely: refreshing the Text inventory must not drop
        the ones whose names it would not generate itself."""
        from services.export_foundation import KEEP_IMPORTED_TEXTS, _keep_imported_article_texts

        if not isinstance(snapshot.workflow_state, dict):
            snapshot.workflow_state = {}
        snapshot.workflow_state[KEEP_IMPORTED_TEXTS] = {"enabled": True}
        # Article texts under the article code, before a page derives a blank or
        # English-only block there that an export would take for an edit.
        _keep_imported_article_texts(snapshot)

    def mark_mdb_working_saved(self) -> None:
        self._mdb_working_saved_revision = self._mdb_working_revision

    @property
    def mdb_working_modified(self) -> bool:
        """True when the working copy changed since it was loaded or saved.

        Revision based: each page has its own MDB snapshot manager, and loading
        the shared copy into another one resets ``snapshot.status``.
        """
        return (
            self._mdb_working_snapshot is not None
            and self._mdb_working_revision != self._mdb_working_saved_revision
        )

    @property
    def mdb_export_snapshot(self) -> Snapshot | None:
        return self._mdb_export_snapshot

    @property
    def qa_snapshot(self) -> Snapshot | None:
        return self._qa_snapshot

    @property
    def mdb_pdm_reconciliation(self):
        """Result of the automatic MDB -> PDM retrieval (``None`` before one has run)."""
        return self._mdb_pdm_reconciliation

    @property
    def mdb_pdm_snapshot(self) -> Snapshot | None:
        """The PDM snapshot published by MDB -> PDM retrieval, if it is still the PDM source."""
        snap = self._mdb_pdm_snapshot
        return snap if snap is not None and snap is self._pdm_snapshot else None

    def register_mdb_pdm_reconciliation(self, reconciliation, published_snapshot=None) -> None:
        self._mdb_pdm_reconciliation = reconciliation
        self._mdb_pdm_snapshot = published_snapshot
        if published_snapshot is not None:
            # Automatic: link the retrieved PDM structure into the MDB working copy.
            self._auto_link_pdm_into_mdb(published_snapshot)

    _PDM_TO_MDB_FIELDS = (
        "name", "description", "status", "source", "notes",
        "is_super_item", "weight_kg", "volume_l", "height", "width", "depth",
    )
    #: Per-article maps keyed by article id that travel with a newly added PDM article.
    _PDM_ARTICLE_ID_MAPS = (
        "article_property_value_ids", "article_short_texts", "article_long_texts",
        "article_class_ids", "article_code_scheme_ids",
    )

    def _pdm_to_mdb_pair(self, pdm_snapshot: Snapshot | None):
        source = pdm_snapshot or self.mdb_pdm_snapshot or self._pdm_snapshot
        return source, self._mdb_working_snapshot

    def preview_pdm_to_mdb_changes(self, pdm_snapshot: Snapshot | None = None) -> list[dict]:
        """Compare PDM (read-only) against the editable MDB working copy.

        MDB articles are related to PDM articles by exact code or through the
        MDB -> PDM enrichment reconciliation (MDB base code -> PDM items). Each
        returned entry has ``kind``:

        * ``matched``        - related to PDM, no field differences
        * ``changed``        - field / Product Range differences (``fields``: mdb vs pdm)
        * ``new``            - PDM article not related to any MDB article
        * ``missing_in_pdm`` - MDB article with no PDM relation (informational;
          it is never deleted)

        Nothing is mutated; the imported MDB baseline is not read at all.
        """
        from services.pdm_mdb_relations import (
            code_key, pdm_articles_by_code, range_name, reconciliation_by_code,
            resolve_pdm_articles, resolve_pdm_product_ids,
        )
        source, target = self._pdm_to_mdb_pair(pdm_snapshot)
        if source is None or target is None:
            return []
        pdm_index = pdm_articles_by_code(source)
        recon_index = reconciliation_by_code(self._mdb_pdm_reconciliation)
        mdb_ranges = getattr(target, "product_range", {}) or {}
        related_pdm: set[int] = set()
        changes: list[dict] = []
        for current in (target.articles or []):
            code = str(current.code or "").strip()
            if not code:
                continue
            related = resolve_pdm_articles(code, pdm_index, recon_index)
            related_pdm.update(id(article) for article in related)
            product_ids = resolve_pdm_product_ids(code, pdm_index, recon_index)
            if not product_ids:
                record = recon_index.get(code_key(code))
                changes.append({
                    "code": code, "kind": "missing_in_pdm", "fields": {},
                    "reason": (getattr(record, "reason", "") or getattr(record, "status", "")
                               if record is not None else "No PDM article with this code"),
                })
                continue
            proposed: dict = {}
            exact = next((a for a in related if code_key(a.code) == code_key(code)), None)
            if exact is not None:
                for name in self._PDM_TO_MDB_FIELDS:
                    new_value = getattr(exact, name, None)
                    old_value = getattr(current, name, None)
                    if new_value in (None, "") or new_value == old_value:
                        continue
                    proposed[name] = {"mdb": old_value, "pdm": new_value}
            pdm_ranges = list(dict.fromkeys(
                name for name in (range_name(source, pid) for pid in product_ids) if name))
            mdb_range = str(mdb_ranges.get(str(current.product_id or ""), "") or "").strip()
            if pdm_ranges and mdb_range not in pdm_ranges:
                proposed["product_range"] = {"mdb": mdb_range or None,
                                             "pdm": ", ".join(pdm_ranges)}
            changes.append({
                "code": code, "kind": "changed" if proposed else "matched",
                "fields": proposed,
                "pdm_article_id": getattr(exact, "id", None) if exact is not None else None,
                "pdm_product_ids": product_ids,
            })
        seen_new: set[str] = set()
        removed = {code_key(c) for c in
                   self.pdm_link_state(target).get("removed_article_codes", [])}
        for incoming in (source.articles or []):
            code = str(incoming.code or "").strip()
            if not code or id(incoming) in related_pdm or code_key(code) in seen_new:
                continue
            seen_new.add(code_key(code))
            proposed = {
                name: {"mdb": None, "pdm": getattr(incoming, name, None)}
                for name in self._PDM_TO_MDB_FIELDS
                if getattr(incoming, name, None) not in (None, "")
            }
            pdm_range = range_name(source, incoming.product_id)
            if pdm_range:
                proposed["product_range"] = {"mdb": None, "pdm": pdm_range}
            changes.append({
                "removed": code_key(code) in removed,
                "code": code, "kind": "new", "fields": proposed,
                "pdm_article_id": incoming.id,
                "pdm_product_ids": [str(incoming.product_id or "")],
            })
        return changes

    def apply_pdm_to_mdb_working_copy(
        self, accepted, pdm_snapshot: Snapshot | None = None
    ) -> dict:
        """Apply explicitly accepted PDM proposals to the MDB working copy.

        ``accepted`` is either an iterable of article codes (all proposed
        fields) or a mapping ``code -> iterable of field names``. PDM is
        read-only and the imported MDB baseline is never touched. Existing MDB
        article identities (id, code, product_id) are kept; only accepted
        fields with a non-empty PDM value are written. New PDM articles are
        copied in and given an engineering member so the Articles workspace
        shows them. Nothing is ever deleted.
        """
        from services.pdm_mdb_relations import code_key
        source, target = self._pdm_to_mdb_pair(pdm_snapshot)
        if source is None or target is None:
            raise ValueError("Both PDM reference data and an MDB working copy are required.")
        if target is self._mdb_import_snapshot:
            raise RuntimeError("Refusing to modify the imported MDB baseline.")
        if isinstance(accepted, dict):
            selection = {code_key(code): (None if fields is None else set(fields))
                         for code, fields in accepted.items()}
        else:
            selection = {code_key(code): None for code in (accepted or [])}
        selection = {key: fields for key, fields in selection.items() if key}
        result = {"updated": 0, "added": 0, "unchanged": 0}
        if not selection:
            return result
        proposals = {code_key(c["code"]): c for c in self.preview_pdm_to_mdb_changes(source)}
        target_by_code = {code_key(a.code): a for a in (target.articles or []) if code_key(a.code)}
        source_by_id = {str(a.id): a for a in (source.articles or []) if a.id}
        used_ids = {str(a.id) for a in (target.articles or []) if a.id}
        touched_products: set[str] = set()
        added_any = False
        for key, fields in selection.items():
            proposal = proposals.get(key)
            if proposal is None or proposal["kind"] not in ("changed", "new"):
                continue
            wanted = set(proposal["fields"]) if fields is None else (fields & set(proposal["fields"]))
            if proposal["kind"] == "new":
                incoming = source_by_id.get(str(proposal.get("pdm_article_id")))
                if incoming is None or key in target_by_code:
                    continue
                clone = copy.deepcopy(incoming)
                if not clone.id or str(clone.id) in used_ids:
                    clone.id = uuid4().hex
                used_ids.add(str(clone.id))
                target.articles.append(clone)
                target_by_code[key] = clone
                for name in self._PDM_ARTICLE_ID_MAPS:
                    src = getattr(source, name, None) or {}
                    dst = getattr(target, name, None)
                    if isinstance(dst, dict) and str(incoming.id) in src:
                        dst[str(clone.id)] = copy.deepcopy(src[str(incoming.id)])
                from services.pdm_mdb_definition_matching import PROPERTY, ids_of

                matched = ids_of(self.pdm_link_state(target).get("matched_values"), PROPERTY)
                chosen = target.article_property_value_ids.get(str(clone.id))
                if chosen:
                    target.article_property_value_ids[str(clone.id)] = list(
                        dict.fromkeys(matched.get(str(i), i) for i in chosen))
                touched_products.update(p for p in proposal.get("pdm_product_ids", []) if p)
                link = self.pdm_link_state(target)
                if link.get("removed_article_codes"):   # explicitly accepted again
                    link["removed_article_codes"] = [
                        c for c in link["removed_article_codes"] if code_key(c) != key]
                result["added"] += 1
                added_any = True
                continue
            current = target_by_code.get(key)
            if current is None:
                continue
            changed = False
            for name in wanted - {"product_range"}:
                value = proposal["fields"][name]["pdm"]
                if value in (None, "") or getattr(current, name, None) == value:
                    continue
                setattr(current, name, value)
                changed = True
            if "product_range" in wanted:
                touched_products.update(p for p in proposal.get("pdm_product_ids", []) if p)
                changed = True
            result["updated" if changed else "unchanged"] += 1
        # PDM product metadata is added under PDM product ids only; existing
        # MDB product entries are never overwritten.
        for name in ("product_range", "product_order_code_format"):
            src = getattr(source, name, None) or {}
            dst = getattr(target, name, None)
            if not isinstance(dst, dict):
                continue
            for pid in touched_products:
                if pid in src and pid not in dst:
                    dst[pid] = copy.deepcopy(src[pid])
        if added_any:
            if target.product is None and source.product is not None:
                target.product = copy.deepcopy(source.product)
            if target.product is not None:
                target.product.articles = list(target.articles)
            try:
                self.engineering_initialization_service.sync(target)
            except Exception:  # pragma: no cover - engineering is a view aid only
                import logging
                logging.getLogger(__name__).exception("Engineering sync after PDM -> MDB apply failed")
        self._mdb_working_revision += 1
        return result

    #: Per-article maps (keyed by article id / ItemId) carried with a linked PDM article.
    _PDM_LINKED_ID_MAPS = _PDM_ARTICLE_ID_MAPS + (
        "article_components", "article_varcond_terms", "article_prefix_length",
    )
    #: Per-article maps keyed by article code.
    _PDM_LINKED_CODE_MAPS = ("base_length_overrides", "component_head_attrs")
    #: Per-product maps (keyed by PDM product id); existing MDB entries are kept.
    _PDM_LINKED_PRODUCT_MAPS = (
        "product_range", "product_order_code_format",
        "product_property_value_ids", "product_option_value_ids",
    )
    #: Id-keyed record collections shared by the linked articles.
    _PDM_LINKED_COLLECTIONS = (
        "properties", "property_values", "options", "option_values",
    )
    #: Attribute-workspace maps keyed by PDM property / value / option / class /
    #: scheme ids. PDM ids never collide with native MDB ids (``mdb:...``), so a
    #: key-absent merge is additive and idempotent and never overwrites MDB data.
    _PDM_LINKED_STRUCTURE_MAPS = (
        "attribute_range", "value_range", "attribute_category",
        "attribute_value_exclusions", "attribute_option_dependencies",
        "option_option_dependencies", "option_increments",
        "config_code_overrides", "config_value_codes", "config_ignore_overrides",
        "class_group_names", "mdb_export_property_overrides", "mdb_class_types",
        "code_schemes",
    )
    #: Grouping configuration taken from PDM only when the MDB had no articles.
    _PDM_LINKED_GROUPING_FIELDS = (
        "class_group_basis", "split_classes_by_group",
    )
    #: ``workflow_state`` key recording what was linked from PDM (provenance).
    PDM_LINK_STATE_KEY = "pdm_link"

    @property
    def mdb_working_revision(self) -> int:
        """Bumped whenever the MDB working copy changes in place (link / edit)."""
        return self._mdb_working_revision

    def bump_mdb_working_revision(self, *_args) -> None:
        self._mdb_working_revision += 1

    @classmethod
    def pdm_link_state(cls, snapshot: Snapshot | None) -> dict:
        """Provenance of PDM-linked records in an MDB working copy (may be empty)."""
        state = getattr(snapshot, "workflow_state", None)
        if not isinstance(state, dict):
            return {}
        value = state.get(cls.PDM_LINK_STATE_KEY)
        return value if isinstance(value, dict) else {}

    def link_pdm_structure_into_mdb_working_copy(
        self, pdm_snapshot: Snapshot | None = None, scope: str = "related",
        product_ids: set[str] | None = None,
    ) -> dict:
        """Make the PDM product structure available in the MDB working copy.

        Automatic, structural and additive (PDM read-only, imported MDB baseline
        untouched, nothing deleted, no existing MDB article value changed):

        * ``scope="all"`` (Load to Session) or an empty working copy -> every
          PDM article of the snapshot is linked in, or only those of
          ``product_ids`` when given;
        * ``scope="related"`` on a populated copy -> each MDB article is matched
          to PDM by exact code, the enrichment reconciliation items, or the PDM
          base it is (``NOATE1`` -> the PDM variant items grouped under it).

        A linked PDM article is copied with its own id (when free) together with
        its property-value / text / class / code-scheme / BOM / varcond / prefix
        links and its PDM engineering family + member (``reduced_article``). The
        complete Attribute workspace structure is merged as well: properties,
        values, options, relation objects, text blocks, attribute/value ranges,
        configuration codes, engineering property definitions, engineering
        classes (widths, type, usage, text block, relation object, values) and
        relationships. Records are de-duplicated by id and, for classes and
        engineering properties, by name, so repeated retrieval never duplicates
        them and native MDB classes/properties are never overwritten. Every
        linked record id is recorded in ``workflow_state["pdm_link"]`` so the
        MDB workspace can keep PDM-linked and native MDB records apart.

        Changed values of articles already in the MDB are left for the existing
        PDM -> MDB review (``preview_pdm_to_mdb_changes`` / apply).
        """
        from models.engineering_family import EngineeringFamily
        from services.pdm_mdb_definition_matching import (
            OPTION, PROPERTY, ids_of, match_definitions,
        )
        from services.pdm_mdb_relations import (
            code_key, pdm_articles_by_base, pdm_articles_by_code, reconciliation_by_code,
            resolve_pdm_articles,
        )
        source = pdm_snapshot or self.mdb_pdm_snapshot or self._pdm_snapshot
        target = self._mdb_working_snapshot
        result = {"linked": 0, "matched_mdb": 0, "structure": 0}
        if source is None or target is None or source is target:
            return result
        if target is self._mdb_import_snapshot:
            raise RuntimeError("Refusing to modify the imported MDB baseline.")
        target_codes = {code_key(a.code) for a in (target.articles or []) if code_key(a.code)}
        was_empty = not target_codes
        pdm_index = pdm_articles_by_code(source)
        try:   # same tier-3 fallback the PDM Articles view uses
            price_base_of = self.xocd_export_service._price_base_of(source)
        except Exception:
            price_base_of = {}
        base_index = pdm_articles_by_base(source, price_base_of)
        recon_index = reconciliation_by_code(self._mdb_pdm_reconciliation)
        if was_empty or scope == "all":
            wanted = [a for a in (source.articles or []) if code_key(a.code)
                      and (product_ids is None or str(a.product_id) in product_ids)]
        else:
            wanted, seen = [], set()
            for current in (target.articles or []):
                key = code_key(current.code)
                if not key:
                    continue
                related = resolve_pdm_articles(key, pdm_index, recon_index)
                related += base_index.get(key, [])
                if related:
                    result["matched_mdb"] += 1
                for article in related:
                    if id(article) not in seen:
                        seen.add(id(article))
                        wanted.append(article)
        # Articles the user deleted stay deleted; only an explicit "add all"
        # (Load to Session) brings them back.
        removed = {code_key(c) for c in
                   self.pdm_link_state(target).get("removed_article_codes", [])}
        if removed and scope != "all":
            wanted = [a for a in wanted if code_key(a.code) not in removed]
        if not wanted:
            return result
        if not isinstance(getattr(target, "workflow_state", None), dict):
            target.workflow_state = {}
        link_state = target.workflow_state.setdefault(self.PDM_LINK_STATE_KEY, {})
        for name in ("article_ids", "property_ids", "option_ids", "class_ids", "definition_ids"):
            link_state.setdefault(name, [])
        linked_ids = {name: set(map(str, link_state[name])) for name in
                      ("article_ids", "property_ids", "option_ids", "class_ids", "definition_ids")}

        def remember(kind: str, rid) -> None:
            rid = str(rid or "")
            if rid and rid not in linked_ids[kind]:
                linked_ids[kind].add(rid)
                link_state[kind].append(rid)

        added: list[tuple] = []   # (pdm article, clone)
        used_ids = {str(a.id) for a in (target.articles or []) if a.id is not None}
        for incoming in wanted:
            key = code_key(incoming.code)
            if key in target_codes:
                continue          # already in the MDB: values go through review only
            clone = copy.deepcopy(incoming)
            if clone.id is None or str(clone.id) in used_ids:
                clone.id = uuid4().hex
            used_ids.add(str(clone.id))
            target.articles.append(clone)
            target_codes.add(key)
            added.append((incoming, clone))
            remember("article_ids", clone.id)
        if removed and added:
            restored = {code_key(clone.code) for _incoming, clone in added}
            link_state["removed_article_codes"] = [
                c for c in link_state.get("removed_article_codes", [])
                if code_key(c) not in restored]
        # Grouping configuration: an empty MDB adopts the PDM workspace layout.
        if was_empty:
            for name in self._PDM_LINKED_GROUPING_FIELDS:
                if hasattr(source, name):
                    setattr(target, name, copy.deepcopy(getattr(source, name)))
            if not (getattr(target, "ignored_ranges", None) or []):
                target.ignored_ranges = list(getattr(source, "ignored_ranges", None) or [])
        for name in self._PDM_LINKED_ID_MAPS:
            src = getattr(source, name, None) or {}
            dst = getattr(target, name, None)
            if not isinstance(dst, dict):
                continue
            for incoming, clone in added:
                value = src.get(str(incoming.id), src.get(incoming.id))
                if value is not None and str(clone.id) not in dst:
                    dst[str(clone.id)] = copy.deepcopy(value)
        for name in self._PDM_LINKED_CODE_MAPS:
            src = getattr(source, name, None) or {}
            dst = getattr(target, name, None)
            if not isinstance(dst, dict):
                continue
            for incoming, _clone in added:
                code = str(incoming.code or "").strip()
                if code in src and code not in dst:
                    dst[code] = copy.deepcopy(src[code])
        product_ids = {str(i.product_id) for i in wanted if i.product_id}
        for name in self._PDM_LINKED_PRODUCT_MAPS:
            src = getattr(source, name, None) or {}
            dst = getattr(target, name, None)
            if not isinstance(dst, dict):
                continue
            for pid in product_ids:
                if pid in src and pid not in dst:
                    dst[pid] = copy.deepcopy(src[pid])
        # PDM definitions the MDB already holds under its own ids are not added again.
        match = match_definitions(
            source, target, link_state=link_state, pdm_index=pdm_index,
            base_index=base_index, recon_index=recon_index)
        self._record_definition_match(link_state, match)
        # Includes earlier fetches: a record matched once is never added later as
        # a second one because this fetch could not confirm it again.
        skipped: dict[str, set[str]] = {}
        for kind, records, values_name, collection in (
            (PROPERTY, source.properties, "property_values", "properties"),
            (OPTION, source.options, "option_values", "options"),
        ):
            found = set(ids_of(link_state.get("matched"), kind))
            skipped[collection] = found
            skipped[values_name] = {
                str(v.id) for r in records if str(r.id) in found for v in r.values}
        structure = 0
        for name in self._PDM_LINKED_COLLECTIONS:
            src = getattr(source, name, None) or []
            dst = getattr(target, name, None)
            if not isinstance(dst, list):
                continue
            known = {str(getattr(r, "id", "")) for r in dst}
            for record in src:
                rid = str(getattr(record, "id", "") or "")
                if rid in skipped.get(name, ()):
                    continue
                if rid and rid not in known:
                    dst.append(copy.deepcopy(record))
                    known.add(rid)
                    structure += 1
                    if name == "properties":
                        remember("property_ids", rid)
                    elif name == "options":
                        remember("option_ids", rid)
        for name in self._PDM_LINKED_STRUCTURE_MAPS:
            src = getattr(source, name, None) or {}
            dst = getattr(target, name, None)
            if not isinstance(dst, dict) or not isinstance(src, dict):
                continue
            for key, value in src.items():
                if key not in dst:
                    dst[key] = copy.deepcopy(value)
        from services.pdm_mdb_definition_matching import _product_classes
        from services.pdm_value_enrichment import add_new_values

        structure += add_new_values(
            source, target, link_state,
            product_classes=_product_classes(
                source, target, set(linked_ids["article_ids"]),
                pdm_index, base_index, recon_index))
        # Text blocks (property / value display keys) by type and name.
        def block_key(block):
            return (str(getattr(block, "type_code", "") or ""),
                    str(getattr(block, "name", "") or "").casefold())

        known_blocks = {block_key(b) for b in (target.text_blocks or [])}
        for block in (getattr(source, "text_blocks", None) or []):
            key = block_key(block)
            if key[1] and key not in known_blocks:
                target.text_blocks.append(copy.deepcopy(block))
                known_blocks.add(key)
        structure += self._link_pdm_engineering_structure(source, target, added, remember)
        self._apply_definition_match(
            target, link_state, [clone for _i, clone in added], product_ids)
        result["structure"] = structure
        if not added and not structure:
            # Nothing else is new; relation objects may still be.
            result["structure"] = self._transfer_relations_safely(source, target, link_state)
            if result["structure"]:
                self.bump_mdb_working_revision()
            return result
        # Article sets referencing only articles now present in the working copy.
        present = {str(a.id) for a in target.articles}
        known_sets = {str(s.id) for s in (target.article_sets or [])}
        for aset in (source.article_sets or []):
            ids = [str(x) for x in (getattr(aset, "article_ids", None) or [])]
            if str(aset.id) not in known_sets and ids and all(x in present for x in ids):
                target.article_sets.append(copy.deepcopy(aset))
                known_sets.add(str(aset.id))
        # Product hierarchy: the working copy's product root lists its articles.
        if target.product is None and source.product is not None:
            target.product = copy.deepcopy(source.product)
        if target.product is not None:
            target.product.articles = list(target.articles)
        # Engineering hierarchy: mirror the PDM family + member of each linked article.
        families = target.engineering.families
        family_by_id = {str(f.id): f for f in families}
        clone_of = {str(i.id): c for i, c in added}
        for pdm_family in (getattr(source.engineering, "families", None) or []):
            for pdm_member in pdm_family.members:
                clone = clone_of.pop(str(pdm_member.article_id), None)
                if clone is None:
                    continue
                family = family_by_id.get(str(pdm_family.id))
                if family is None:
                    family = EngineeringFamily(id=pdm_family.id, name=pdm_family.name, members=[])
                    families.append(family)
                    family_by_id[str(family.id)] = family
                member = copy.deepcopy(pdm_member)
                member.id = uuid4().hex
                member.article_id = clone.id
                member.family_id = family.id
                family.members.append(member)
        if added:
            self.engineering_initialization_service.sync(target)   # any article without a PDM member
            self._reduce_linked_articles(source, target, [clone for _i, clone in added])
        # Last: relations may bind the articles and base articles recorded above.
        result["structure"] += self._transfer_relations_safely(source, target, link_state)
        result["linked"] = len(added)
        self.bump_mdb_working_revision()
        return result

    def transfer_pdm_relations(self, pdm_snapshot: Snapshot | None = None) -> int:
        """Bring PDM relation objects into the MDB working copy (additive)."""
        source = pdm_snapshot or self._pdm_snapshot
        target = self._mdb_working_snapshot
        if source is None or target is None or source is target:
            return 0
        if not isinstance(target.workflow_state, dict):
            target.workflow_state = {}
        had_state = self.PDM_LINK_STATE_KEY in target.workflow_state
        link_state = target.workflow_state.setdefault(self.PDM_LINK_STATE_KEY, {})
        changes = self._transfer_relations_safely(source, target, link_state)
        if not had_state and not link_state:
            del target.workflow_state[self.PDM_LINK_STATE_KEY]
        if changes:
            self.bump_mdb_working_revision()
        return changes

    def _transfer_relations_safely(self, source, target, link_state: dict) -> int:
        from services.pdm_relation_transfer import transfer_relations

        try:
            price_base_of = self.xocd_export_service._price_base_of(source)
        except Exception:
            price_base_of = {}
        codes = {str(a.code or "").strip() for a in target.articles}
        bases = {str(price_base_of.get(c) or "").strip() for c in codes} - {""}
        try:
            return transfer_relations(source, target, link_state, bases)
        except Exception:  # pragma: no cover - linking must never break a load
            import logging
            logging.getLogger(__name__).exception("PDM relation object transfer failed")
            return 0

    @staticmethod
    def _record_definition_match(link_state: dict, match) -> None:
        """Accumulate what was matched / needs review (ids are stable across fetches)."""
        for name, found in (("matched", match.definitions), ("matched_values", match.values),
                            ("matched_labels", match.labels),
                            ("option_names", match.option_names)):
            link_state.setdefault(name, {}).update(found)
        review = link_state.setdefault("ambiguous", {})
        review.update(match.ambiguous)
        for rid in match.definitions:
            review.pop(rid, None)

    @staticmethod
    def _apply_definition_match(target, link_state: dict, articles, product_ids) -> None:
        """Point the linked PDM references at the MDB definitions and values."""
        from services.pdm_mdb_definition_matching import OPTION, PROPERTY, ids_of

        matched, matched_values = link_state.get("matched"), link_state.get("matched_values")
        if not matched and not matched_values:
            return
        # PDM classes and relationships name a property or an option; attribute first.
        definitions = {**ids_of(matched, OPTION), **ids_of(matched, PROPERTY)}
        values = ids_of(matched_values, PROPERTY)
        option_values = ids_of(matched_values, OPTION)

        def remap(ids, table=values):
            return list(dict.fromkeys(table.get(str(i), i) for i in ids))

        for name, keys, table in (
            ("article_property_value_ids", [str(a.id) for a in articles], values),
            ("product_property_value_ids", list(product_ids), values),
            ("product_option_value_ids", list(product_ids), option_values),
        ):
            mapping = getattr(target, name, None)
            if isinstance(mapping, dict):
                for key in keys:
                    if key in mapping:
                        mapping[key] = remap(mapping[key], table)
        engineering = target.engineering
        linked_classes = {str(i) for i in link_state.get("class_ids", [])}
        for cls in engineering.classes:
            if str(cls.id) not in linked_classes:
                continue
            for assignment in cls.properties:
                assignment.property_id = definitions.get(
                    str(assignment.property_id), assignment.property_id)
                for value in assignment.values:
                    value.value_id = values.get(str(value.value_id), value.value_id)
        relations = engineering.relationships
        for article in articles:
            aid = str(article.id)
            if aid in relations.article_to_properties:
                relations.article_to_properties[aid] = list(dict.fromkeys(
                    definitions.get(str(p), p) for p in relations.article_to_properties[aid]))
            if aid in relations.article_property_values:
                relations.article_property_values[aid] = {
                    definitions.get(str(p), p): values.get(str(v), v)
                    for p, v in relations.article_property_values[aid].items()}
        for pdm_id, native_id in definitions.items():
            moved = relations.property_to_values.pop(pdm_id, None)
            if moved:
                merged = relations.property_to_values.setdefault(native_id, [])
                merged.extend(v for v in remap(moved) if v not in merged)

    def _reduce_linked_articles(self, source, target, articles) -> None:
        """Record the base article of newly linked PDM variants on their members.

        Only articles just linked in are touched, and a base PDM already set is
        kept. Imported MDB articles are never re-coded.
        """
        try:
            price_base_of = self.xocd_export_service._price_base_of(source)
        except Exception:
            return
        code_of = {str(a.id): str(a.code or "").strip() for a in articles}
        for family in target.engineering.families:
            for member in family.members:
                code = code_of.get(str(member.article_id))
                base = str(price_base_of.get(code) or "").strip() if code else ""
                if base and base != code and not str(member.reduced_article or "").strip():
                    member.reduced_article = base

    @staticmethod
    def _link_pdm_engineering_structure(source, target, added, remember) -> int:
        """Merge PDM engineering property definitions, classes and relationships.

        De-duplicated by id and (case-insensitively) by name: a PDM class or
        engineering property whose name already exists in the MDB working copy
        is not copied again and never overwrites the MDB record; class property
        assignments of copied classes are remapped onto the existing definition.
        """
        src_eng = getattr(source, "engineering", None)
        dst_eng = getattr(target, "engineering", None)
        if src_eng is None or dst_eng is None:
            return 0
        changed = 0
        def_by_id = {str(d.id): d for d in dst_eng.properties}
        def_by_name = {str(d.name or "").casefold(): d for d in dst_eng.properties if d.name}
        def_remap: dict[str, str] = {}
        for definition in (src_eng.properties or []):
            did = str(definition.id or "")
            if not did:
                continue
            if did in def_by_id:
                def_remap[did] = did
                continue
            existing = def_by_name.get(str(definition.name or "").casefold())
            if existing is not None:
                def_remap[did] = str(existing.id)
                continue
            clone = copy.deepcopy(definition)
            dst_eng.properties.append(clone)
            def_by_id[did] = clone
            if clone.name:
                def_by_name[str(clone.name).casefold()] = clone
            def_remap[did] = did
            remember("definition_ids", did)
            changed += 1
        class_ids = {str(c.id) for c in dst_eng.classes}
        class_names = {str(c.name or "").casefold() for c in dst_eng.classes}
        for cls in (src_eng.classes or []):
            cid, cname = str(cls.id or ""), str(cls.name or "").casefold()
            if not cid or cid in class_ids or (cname and cname in class_names):
                continue
            clone = copy.deepcopy(cls)
            for assignment in clone.properties:
                pid = str(assignment.property_id or "")
                assignment.property_id = def_remap.get(pid, pid)
            dst_eng.classes.append(clone)
            class_ids.add(cid)
            class_names.add(cname)
            remember("class_ids", cid)
            changed += 1
        # Relationships: article-keyed views follow the cloned article ids.
        src_rel = getattr(src_eng, "relationships", None)
        dst_rel = getattr(dst_eng, "relationships", None)
        if src_rel is not None and dst_rel is not None:
            for incoming, clone in added:
                aid, cid = str(incoming.id), str(clone.id)
                props = src_rel.article_to_properties.get(aid)
                if props is not None and cid not in dst_rel.article_to_properties:
                    dst_rel.article_to_properties[cid] = list(props)
                values = src_rel.article_property_values.get(aid)
                if values is not None and cid not in dst_rel.article_property_values:
                    dst_rel.article_property_values[cid] = dict(values)
            for pid, values in (src_rel.property_to_values or {}).items():
                merged = dst_rel.property_to_values.setdefault(pid, [])
                for value in values:
                    if value not in merged:
                        merged.append(value)
        return changed

    def link_loaded_pdm_product_into_mdb(
        self, pdm_snapshot: Snapshot | None = None, product_ids: set[str] | None = None,
    ) -> dict:
        """Load to Session: link the complete loaded PDM product into the MDB copy."""
        if self._mdb_working_snapshot is None:
            return {"linked": 0, "matched_mdb": 0, "structure": 0}
        try:
            return self.link_pdm_structure_into_mdb_working_copy(
                pdm_snapshot, scope="all", product_ids=product_ids)
        except Exception:  # pragma: no cover - linking must never break a load
            import logging
            logging.getLogger(__name__).exception("PDM -> MDB structure linking failed")
            return {"linked": 0, "matched_mdb": 0, "structure": 0}

    def _auto_link_pdm_into_mdb(self, pdm_snapshot: Snapshot | None = None) -> None:
        if self._mdb_working_snapshot is None:
            return
        try:
            self.link_pdm_structure_into_mdb_working_copy(pdm_snapshot)
        except Exception:  # pragma: no cover - linking must never break a load
            import logging
            logging.getLogger(__name__).exception("PDM -> MDB structure linking failed")

    def register_mdb_import_snapshot(self, snapshot: Snapshot | None) -> None:
        """Store imported MDB state and invalidate PDM data enriched for an older MDB.

        A PDM snapshot published by MDB enrichment belongs to that exact MDB
        inventory. Keeping it after a different MDB is opened makes the PDM
        source tab show stale articles. Independently loaded PDM snapshots are
        not discarded; only the snapshot tracked as the previous MDB
        enrichment result is invalidated here.
        """
        if snapshot is not self._mdb_import_snapshot:
            self._mdb_pdm_reconciliation = None  # describes the previous MDB
            self._mdb_pdm_snapshot = None
            self._mdb_working_snapshot = (
                self.prepare_mdb_working_snapshot(snapshot) if snapshot is not None else None
            )
        self._mdb_import_snapshot = snapshot
        if snapshot is not None and self._pdm_snapshot is not None:
            self._auto_link_pdm_into_mdb(self._pdm_snapshot)
        if self._snapshot_source == "mdb_import":
            if snapshot is None:
                self.snapshot_manager.clear_snapshot()
            else:
                self.snapshot_manager.load_snapshot(snapshot)

    def register_mdb_export_snapshot(self, snapshot: Snapshot | None) -> None:
        """Store Development output prepared for MDB export."""
        self._mdb_export_snapshot = snapshot

    def register_qa_snapshot(self, snapshot: Snapshot | None) -> None:
        """Store QA state independently from imported and exported MDB data."""
        self._qa_snapshot = snapshot

    def prepare_qa_snapshot(self, source: Snapshot | None = None) -> Snapshot:
        """Replace QA state with an independently identified source copy."""
        source = source or self._mdb_import_snapshot
        if source is None:
            raise ValueError("An MDB Import Snapshot is required to prepare QA state")

        snapshot = copy.deepcopy(source)
        snapshot.id = uuid4().hex
        snapshot.metadata.source = "QA"
        self.register_qa_snapshot(snapshot)
        return snapshot

    def ensure_qa_snapshot(self) -> Snapshot | None:
        """Lazily seed QA state from MDB Import without tracking later replacements."""
        if self._qa_snapshot is None and self._mdb_import_snapshot is not None:
            return self.prepare_qa_snapshot()
        return self._qa_snapshot

    def prepare_mdb_export_snapshot(self, development_snapshot: Snapshot) -> Snapshot:
        """Capture Development's current state as the MDB Export Snapshot."""
        snapshot = copy.deepcopy(development_snapshot)
        snapshot.id = uuid4().hex
        self.register_mdb_export_snapshot(snapshot)
        return snapshot

    def register_pdm_snapshot(self, snapshot: Snapshot | None) -> None:
        if snapshot is not self._pdm_snapshot:
            # PDM relations not yet linked are not lost when the PDM data is replaced.
            self.transfer_pdm_relations(self._pdm_snapshot)
            self._mdb_export_snapshot = None
            self.pdm_fetch_status = ""
        self._pdm_snapshot = snapshot
        if snapshot is not None:
            self._auto_link_pdm_into_mdb(snapshot)
        if self._snapshot_source == "pdm":
            if snapshot is None:
                self.snapshot_manager.clear_snapshot()
            else:
                self.snapshot_manager.load_snapshot(snapshot)

    def adopt_loaded_pdm_snapshot(self) -> Snapshot | None:
        """Register the snapshot a PDM load just made active as the PDM snapshot.

        PDMService / ProjectService load straight into the snapshot manager.
        The MDB workspace reads upstream data from ``pdm_snapshot``, so every
        load path must publish its result here (as the single-product load
        does). The previously selected source is restored afterwards, so an
        active MDB source keeps its own snapshot.
        """
        snapshot = self.snapshot_manager.get_active_snapshot()
        if snapshot is None or snapshot is self._mdb_import_snapshot:
            # Never alias the released MDB baseline as the PDM source.
            return None
        self.register_pdm_snapshot(snapshot)
        if self._snapshot_source != "pdm":
            self.activate_snapshot_source(self._snapshot_source)
        return snapshot

    def activate_snapshot_source(self, source: str) -> None:
        if source not in {"pdm", "mdb_import"}:
            raise ValueError(f"Unknown snapshot source: {source}")
        self._snapshot_source = source
        snapshot = self._pdm_snapshot if source == "pdm" else self._mdb_import_snapshot
        if snapshot is None:
            self.snapshot_manager.clear_snapshot()
        else:
            self.snapshot_manager.load_snapshot(snapshot)

    def clear_active_snapshot(self) -> None:
        if self._snapshot_source == "pdm":
            self._pdm_snapshot = None
            self._mdb_export_snapshot = None
        else:
            self._mdb_import_snapshot = None
            self._mdb_working_snapshot = None
        self.snapshot_manager.clear_snapshot()

    def set_product_registry(self, products) -> None:
        for product in products:
            pid = getattr(product, "id", None)
            if pid is None:
                continue
            name = getattr(product, "name", "") or ""
            if name or str(pid) not in self._product_names:
                self._product_names[str(pid)] = name

    def product_name(self, product_id) -> str:
        if not product_id:
            return ""
        return self._product_names.get(str(product_id), "")

    def product_type_name(self, product_id) -> str:
        name = self.product_name(product_id)
        return name.split("/")[0].strip() if name else ""

    @property
    def event_bus(self) -> EventBus:
        if self._event_bus is None:
            self._event_bus = EventBus()
        return self._event_bus

    @property
    def activity_service(self) -> ActivityService:
        if self._activity_service is None:
            self._activity_service = ActivityService(event_bus=self.event_bus)
        return self._activity_service

    @property
    def loading_engine(self):
        if self._loading_engine is None:
            from services.loading import LoadingEngine
            self._loading_engine = LoadingEngine(self)
        return self._loading_engine

    @property
    def project_service(self) -> ProjectService:
        return self.get_service(ProjectService)

    @property
    def snapshot_service(self) -> SnapshotService:
        return self.get_service(SnapshotService)

    @property
    def pdm_service(self) -> PDMService:
        return self.get_service(PDMService)

    @property
    def mdb_service(self) -> MDBService:
        return self.get_service(MDBService)

    @property
    def mdb_export_session_service(self) -> MdbExportSessionService:
        return self.get_service(MdbExportSessionService)

    @property
    def article_mdb_export_service(self) -> ArticleMdbExportService:
        return self.get_service(ArticleMdbExportService)

    @property
    def workflow_mdb_export_service(self) -> WorkflowMdbExportService:
        return self.get_service(WorkflowMdbExportService)

    @property
    def mdb_export_foundation_service(self) -> MdbExportFoundationService:
        """Shared planning/comparison/transaction primitives for workflow exporters."""
        return self.get_service(MdbExportFoundationService)

    @property
    def mdb_reverse_engineering_service(self) -> MdbReverseEngineeringService:
        return self.get_service(MdbReverseEngineeringService)

    @property
    def pdm_mdb_parity_service(self) -> PdmMdbParityService:
        return self.get_service(PdmMdbParityService)

    @property
    def maintenance_repository_link_service(self) -> MaintenanceRepositoryLinkService:
        return self.get_service(MaintenanceRepositoryLinkService)

    @property
    def metatype_repository_service(self) -> MetatypeRepositoryService:
        return self.get_service(MetatypeRepositoryService)

    @property
    def metatype_table_loader_service(self) -> MetatypeTableLoaderService:
        return self.get_service(MetatypeTableLoaderService)

    @property
    def metatype_relationship_service(self) -> MetatypeRelationshipService:
        return self.get_service(MetatypeRelationshipService)

    @property
    def metatype_creation_service(self) -> MetatypeCreationService:
        return self.get_service(MetatypeCreationService)

    @property
    def metatype_article_service(self) -> MetatypeArticleService:
        return self.get_service(MetatypeArticleService)

    @property
    def metatype_pattern_service(self) -> MetatypePatternService:
        return self.get_service(MetatypePatternService)

    @property
    def metatype_series_service(self) -> MetatypeSeriesService:
        return self.get_service(MetatypeSeriesService)

    @property
    def article_service(self) -> ArticleService:
        return self.get_service(ArticleService)

    @property
    def property_service(self) -> PropertyService:
        return self.get_service(PropertyService)

    @property
    def property_value_service(self) -> PropertyValueService:
        return self.get_service(PropertyValueService)

    @property
    def option_service(self) -> OptionService:
        return self.get_service(OptionService)

    @property
    def option_value_service(self) -> OptionValueService:
        return self.get_service(OptionValueService)

    @property
    def product_profile_service(self) -> ProductProfileService:
        return self.get_service(ProductProfileService)

    @property
    def candidate_strategy_service(self) -> CandidateStrategyService:
        """Additional legacy-PDM candidate proposals; never the validator."""
        return self.get_service(CandidateStrategyService)

    @property
    def pdm_family_reduction_service(self) -> PDMFamilyReductionService:
        """Legacy ProductsList boundary validator for reduction candidates."""
        return self.get_service(PDMFamilyReductionService)

    @property
    def engineering_text_service(self) -> EngineeringTextService:
        return self.get_service(EngineeringTextService)

    @property
    def engineering_relation_service(self) -> EngineeringRelationService:
        return self.get_service(EngineeringRelationService)

    @property
    def engineering_artbase_service(self) -> EngineeringArtbaseService:
        return self.get_service(EngineeringArtbaseService)

    @property
    def engineering_value_table_service(self) -> EngineeringValueTableService:
        return self.get_service(EngineeringValueTableService)

    @property
    def validation_service(self) -> ValidationService:
        return self.get_service(ValidationService)

    @property
    def price_list_service(self) -> PriceListService:
        return self.get_service(PriceListService)

    @property
    def mdb_pdm_enrichment_service(self) -> MdbPdmEnrichmentService:
        return self.get_service(MdbPdmEnrichmentService)

    @property
    def mdb_reconcile_service(self) -> MdbReconcileService:
        return self.get_service(MdbReconcileService)

    @property
    def distribution_region_service(self) -> DistributionRegionService:
        return self.get_service(DistributionRegionService)

    @property
    def xocd_export_service(self) -> XocdExportService:
        return self.get_service(XocdExportService)

    @property
    def xocd_svn_service(self) -> XocdSvnService:
        return XocdSvnService()

    @property
    def ocd_export_service(self) -> OcdExportService:
        return self.get_service(OcdExportService)

    @property
    def shared_full_export_service(self) -> SharedFullExportService:
        return self.get_service(SharedFullExportService)

    @property
    def price_update_service(self) -> PriceUpdateService:
        return self.get_service(PriceUpdateService)

    @property
    def version_update_service(self) -> VersionUpdateService:
        return self.get_service(VersionUpdateService)

    @property
    def sif_validation_service(self) -> SifValidationService:
        return self.get_service(SifValidationService)

    @property
    def obx_validation_service(self) -> ObxValidationService:
        return self.get_service(ObxValidationService)

    @property
    def pip_service(self) -> PipService:
        return self.get_service(PipService)

    @property
    def obx_service(self) -> OBXService:
        return self.get_service(OBXService)

    @property
    def article_obx_service(self) -> ArticleObxService:
        return self.get_service(ArticleObxService)

    @property
    def article_permutation_service(self) -> ArticlePermutationService:
        return self.get_service(ArticlePermutationService)

    @property
    def engineering_initialization_service(self) -> EngineeringInitializationService:
        return self.get_service(EngineeringInitializationService)

    @property
    def engineering_family_service(self) -> EngineeringFamilyService:
        return self.get_service(EngineeringFamilyService)

    @property
    def engineering_member_service(self) -> EngineeringMemberService:
        return self.get_service(EngineeringMemberService)

    @property
    def engineering_property_service(self) -> EngineeringPropertyService:
        return self.get_service(EngineeringPropertyService)

    @property
    def engineering_class_service(self) -> EngineeringClassService:
        return self.get_service(EngineeringClassService)

    @property
    def engineering_assignment_service(self) -> EngineeringAssignmentService:
        return self.get_service(EngineeringAssignmentService)

    @property
    def engineering_reduction_service(self) -> EngineeringReductionService:
        return self.get_service(EngineeringReductionService)

    @property
    def engineering_relationship_service(self) -> EngineeringRelationshipService:
        return self.get_service(EngineeringRelationshipService)

    @property
    def engineering_validation_service(self) -> EngineeringValidationService:
        return self.get_service(EngineeringValidationService)

    @property
    def material_picking_service(self) -> MaterialPickingService:
        return self.get_service(MaterialPickingService)

    @property
    def engineering_generation_service(self) -> EngineeringGenerationService:
        if self._engineering_generation_service is None:
            self._engineering_generation_service = EngineeringGenerationService(self, rules=self._engineering_generation_rules)
        return self._engineering_generation_service

    @property
    def engineering_repository(self) -> EngineeringRepository:
        if self._engineering_repository is None:
            self._engineering_repository = EngineeringRepository(self)
        return self._engineering_repository
