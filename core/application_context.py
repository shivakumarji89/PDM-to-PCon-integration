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
        self._mdb_working_snapshot = snapshot
        return snapshot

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

    def preview_pdm_to_mdb_changes(self, pdm_snapshot: Snapshot | None = None) -> list[dict]:
        """Describe PDM article changes against the editable MDB working copy.

        The imported MDB baseline is never read as a mutation target. Existing
        MDB values are retained until an explicit apply call accepts a proposal.
        """
        source = pdm_snapshot or self._mdb_pdm_snapshot or self._pdm_snapshot
        target = self._mdb_working_snapshot
        if source is None or target is None:
            return []
        fields = ("product_id", "name", "quantity", "description", "status", "source", "notes",
                  "is_super_item", "weight_kg", "volume_l", "height", "width", "depth")
        target_by_code = {
            str(article.code or "").strip().casefold(): article
            for article in (target.articles or []) if str(article.code or "").strip()
        }
        def property_signature(article):
            return sorted(
                (
                    str(getattr(prop, "code", "") or ""),
                    str(getattr(prop, "name", "") or ""),
                    tuple(sorted(
                        (str(getattr(value, "value", "") or ""),
                         str(getattr(value, "code", "") or ""))
                        for value in (getattr(prop, "values", []) or [])
                    )),
                )
                for prop in (getattr(article, "properties", []) or [])
            )

        changes: list[dict] = []
        for incoming in (source.articles or []):
            code = str(incoming.code or "").strip()
            if not code:
                continue
            current = target_by_code.get(code.casefold())
            if current is None:
                proposed = {
                    name: {"mdb": None, "pdm": getattr(incoming, name, None)}
                    for name in fields
                    if getattr(incoming, name, None) not in (None, "")
                }
                product_id = str(incoming.product_id or "")
                pdm_range = (getattr(source, "product_range", {}) or {}).get(product_id, "")
                if pdm_range:
                    proposed["product_range"] = {"mdb": None, "pdm": pdm_range}
                incoming_properties = property_signature(incoming)
                if incoming_properties:
                    proposed["properties"] = {"mdb": [], "pdm": incoming_properties}
                changes.append({
                    "code": code, "kind": "new", "fields": proposed,
                    "pdm_article_id": incoming.id,
                })
                continue
            proposed = {}
            for name in fields:
                new_value = getattr(incoming, name, None)
                old_value = getattr(current, name, None)
                if new_value in (None, "") or new_value == old_value:
                    continue
                proposed[name] = {"mdb": old_value, "pdm": new_value}
            product_id = str(incoming.product_id or current.product_id or "")
            incoming_properties = property_signature(incoming)
            current_properties = property_signature(current)
            if incoming_properties and incoming_properties != current_properties:
                proposed["properties"] = {
                    "mdb": current_properties, "pdm": incoming_properties
                }
            if product_id:
                mdb_range = (getattr(target, "product_range", {}) or {}).get(product_id, "")
                pdm_range = (getattr(source, "product_range", {}) or {}).get(product_id, "")
                if pdm_range and pdm_range != mdb_range:
                    proposed["product_range"] = {"mdb": mdb_range, "pdm": pdm_range}
            if proposed:
                changes.append({
                    "code": code, "kind": "changed", "fields": proposed,
                    "pdm_article_id": incoming.id,
                })
        return changes

    def apply_pdm_to_mdb_working_copy(
        self, accepted_codes, pdm_snapshot: Snapshot | None = None
    ) -> dict:
        """Apply explicitly accepted PDM data to the editable MDB working copy.

        PDM is read-only. The imported MDB baseline is never mutated. In
        addition to article fields, accepted records bring their related
        properties, values, options and article/product lookup metadata into
        the same working snapshot so downstream workflows see a coherent graph.
        """
        source = pdm_snapshot or self._mdb_pdm_snapshot or self._pdm_snapshot
        target = self._mdb_working_snapshot
        if source is None or target is None:
            raise ValueError("Both PDM reference data and an MDB working copy are required.")
        accepted = {str(code).strip().casefold() for code in accepted_codes}
        if not accepted:
            return {"updated": 0, "added": 0, "unchanged": 0}

        fields = (
            "product_id", "name", "quantity", "description", "status", "source",
            "notes", "is_super_item", "weight_kg", "volume_l", "height", "width", "depth",
        )
        target_by_code = {
            str(article.code or "").strip().casefold(): article
            for article in (target.articles or []) if str(article.code or "").strip()
        }
        source_by_code = {
            str(article.code or "").strip().casefold(): article
            for article in (source.articles or [])
            if str(article.code or "").strip().casefold() in accepted
        }
        accepted_source_articles = list(source_by_code.values())
        accepted_source_ids = {str(a.id) for a in accepted_source_articles if a.id}
        accepted_product_ids = {str(a.product_id) for a in accepted_source_articles if a.product_id}

        updated = added = unchanged = 0
        for key, incoming in source_by_code.items():
            current = target_by_code.get(key)
            if current is None:
                current = copy.deepcopy(incoming)
                target.articles.append(current)
                target_by_code[key] = current
                added += 1
                continue
            changed = False
            for name in fields:
                value = getattr(incoming, name, None)
                # Empty PDM values are not destructive proposals.
                if value in (None, ""):
                    continue
                if getattr(current, name, None) != value:
                    setattr(current, name, value)
                    changed = True
            # Keep the MDB article identity stable, but refresh its PDM property
            # relationships for the explicitly accepted article.
            incoming_properties = copy.deepcopy(getattr(incoming, "properties", []) or [])
            if incoming_properties:
                current.properties = incoming_properties
                changed = True
            if changed:
                updated += 1
            else:
                unchanged += 1

        # Merge flat entity indexes by stable PDM IDs. Existing target objects
        # with the same ID are refreshed in place so all relationships stay valid.
        def merge_entities(target_rows, source_rows, accepted_ids, id_attr="id"):
            by_id = {str(getattr(row, id_attr, "")): row for row in target_rows}
            for row in source_rows or []:
                row_id = str(getattr(row, id_attr, "") or "")
                if not row_id or row_id not in accepted_ids:
                    continue
                clone = copy.deepcopy(row)
                existing = by_id.get(row_id)
                if existing is None:
                    target_rows.append(clone)
                    by_id[row_id] = clone
                else:
                    for attr in getattr(clone, "__dataclass_fields__", {}):
                        setattr(existing, attr, getattr(clone, attr))
            return by_id

        source_properties = list(source.properties or [])
        source_options = list(source.options or [])
        property_ids = {
            str(prop.id)
            for article in accepted_source_articles
            for prop in (getattr(article, "properties", []) or [])
            if getattr(prop, "id", None)
        }
        option_ids = set()
        # Product options belong to the accepted products; their values are
        # retained together with the option object.
        accepted_source_options = [
            option for option in (getattr(source.product, "options", []) or [])
            if accepted_product_ids
        ]
        option_ids.update(str(o.id) for o in accepted_source_options if o.id)
        source_properties_by_id = {str(p.id): p for p in source_properties if p.id}
        for article in accepted_source_articles:
            for prop in (getattr(article, "properties", []) or []):
                if getattr(prop, "id", None):
                    property_ids.add(str(prop.id))
                    source_properties_by_id.setdefault(str(prop.id), prop)
        property_ids.update(
            str(value.property_id) for value in (source.property_values or [])
            if getattr(value, "property_id", None) and
            str(value.property_id) in source_properties_by_id
        )
        target_property_by_id = merge_entities(
            target.properties, list(source_properties_by_id.values()), property_ids
        )
        property_value_ids = {
            str(value.id) for prop in source_properties_by_id.values()
            if str(prop.id) in property_ids for value in (prop.values or []) if value.id
        }
        property_value_ids.update(
            str(value.id) for value in (source.property_values or [])
            if value.id and str(getattr(value, "property_id", "")) in property_ids
        )
        target_property_value_by_id = merge_entities(
            target.property_values, source.property_values, property_value_ids
        )
        for prop_id in property_ids:
            prop = target_property_by_id.get(prop_id)
            if prop is not None:
                prop.values = [
                    target_property_value_by_id[str(value.id)]
                    for value in (prop.values or [])
                    if getattr(value, "id", None)
                    and str(value.id) in target_property_value_by_id
                ]

        target_option_by_id = merge_entities(
            target.options, accepted_source_options, option_ids
        )
        option_value_ids = {
            str(value.id) for option in accepted_source_options
            for value in (option.values or []) if value.id
        }
        target_option_value_by_id = merge_entities(
            target.option_values, source.option_values, option_value_ids
        )
        for option_id in option_ids:
            option = target_option_by_id.get(option_id)
            if option is not None:
                option.values = [
                    target_option_value_by_id[str(value.id)]
                    for value in (option.values or [])
                    if getattr(value, "id", None)
                    and str(value.id) in target_option_value_by_id
                ]

        # Rebind article/product relationships to the canonical flat-index
        # objects rather than leaving detached deep-copied duplicates.
        for incoming in accepted_source_articles:
            current = target_by_code.get(str(incoming.code or "").strip().casefold())
            if current is not None:
                current.properties = [
                    target_property_by_id[str(prop.id)]
                    for prop in (getattr(incoming, "properties", []) or [])
                    if getattr(prop, "id", None) and str(prop.id) in target_property_by_id
                ]

        if target.product is None and source.product is not None:
            target.product = copy.deepcopy(source.product)
        elif target.product is not None and accepted_source_options:
            existing_options = {str(o.id): o for o in (target.product.options or []) if o.id}
            for option in accepted_source_options:
                clone = copy.deepcopy(option)
                if str(option.id) in existing_options:
                    index = target.product.options.index(existing_options[str(option.id)])
                    target.product.options[index] = clone
                else:
                    target.product.options.append(clone)

        # Preserve the MDB article IDs for existing rows while carrying across
        # PDM relationship indexes under the source IDs. Also retain text maps.
        article_id_pairs = {}
        for incoming in accepted_source_articles:
            current = target_by_code.get(str(incoming.code or "").strip().casefold())
            if current is not None and incoming.id:
                article_id_pairs[str(incoming.id)] = str(current.id or incoming.id)
        keyed_article_maps = (
            "article_property_value_ids", "article_short_texts", "article_long_texts",
            "article_components", "article_varcond_terms", "article_prefix_length",
            "article_class_ids", "article_code_scheme_ids",
        )
        for name in keyed_article_maps:
            src = getattr(source, name, {}) or {}
            dst = getattr(target, name, {})
            for source_id, value in src.items():
                key = str(source_id)
                if key in article_id_pairs:
                    dst[article_id_pairs[key]] = copy.deepcopy(value)
        for name in ("product_property_value_ids", "product_option_value_ids",
                     "product_range", "product_order_code_format"):
            src = getattr(source, name, {}) or {}
            dst = getattr(target, name, {})
            for key, value in src.items():
                if str(key) in accepted_product_ids:
                    dst[key] = copy.deepcopy(value)

        # These maps are keyed by article/item code or option/value IDs rather
        # than product ID. Copy only records attributable to accepted articles.
        accepted_codes_norm = set(source_by_code)
        for name in ("article_varcond_terms", "article_components", "article_prefix_length"):
            src = getattr(source, name, {}) or {}
            dst = getattr(target, name, {})
            for key, value in src.items():
                if str(key).strip().casefold() in accepted_codes_norm:
                    dst[key] = copy.deepcopy(value)
        for name in ("option_increments",):
            src = getattr(source, name, {}) or {}
            dst = getattr(target, name, {})
            for key, value in src.items():
                if any(str(code).startswith(str(key)) for code in accepted_codes_norm):
                    dst[key] = copy.deepcopy(value)

        if source.product is not None:
            if target.product is None:
                target.product = copy.deepcopy(source.product)
            target.product.articles = list(target.articles)
            target.product.options = list(target.options)
        return {"updated": updated, "added": added, "unchanged": unchanged}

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
            self._mdb_export_snapshot = None
        self._pdm_snapshot = snapshot
        if self._snapshot_source == "pdm":
            if snapshot is None:
                self.snapshot_manager.clear_snapshot()
            else:
                self.snapshot_manager.load_snapshot(snapshot)

    def adopt_loaded_pdm_snapshot(self) -> Snapshot | None:
        """Register the snapshot a PDM load just made active as the PDM snapshot.

        PDMService / ProjectService load straight into the snapshot manager.
        Maintenance pages resolve their PDM tab from ``pdm_snapshot``, so every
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
