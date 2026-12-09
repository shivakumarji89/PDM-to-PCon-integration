"""Read-only Text Master comparison and review-staging workflow."""
from __future__ import annotations
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import hashlib
import json
import uuid
from typing import Iterable
from data_centre.domains.text_master.models import TextCategory, TextMasterStatus
from data_centre.domains.text_master.repository import TextMasterRepository
from data_centre.domains.text_master.scan_repository import TextMasterScanRepository

SIMILARITY_THRESHOLD = 0.80
MAX_SUGGESTIONS = 3

@dataclass(frozen=True, slots=True)
class TextSourceRecord:
    category: TextCategory | str
    source_text: str
    source_system: str
    series_id: str
    source_entity_type: str
    source_entity_id: str
    source_field: str
    manufacturer: str = ""
    series_name: str = ""
    source_context: dict = field(default_factory=dict)

@dataclass(frozen=True, slots=True)
class TextScanInputIssue:
    record_index: int
    message: str

@dataclass(frozen=True, slots=True)
class TextScanResult:
    refresh_run_id: str
    scanned_count: int
    staged_count: int
    unchanged_source_count: int
    removed_source_count: int
    exact_match_count: int
    new_candidate_count: int
    standardisation_suggestion_count: int
    conflict_count: int
    input_issues: tuple[TextScanInputIssue, ...] = ()
    # Source-record reconciliation: scanned_count == new + changed + recognised, where
    # "recognised" means identity and content are unchanged since the last scan.
    new_source_count: int = 0
    changed_source_count: int = 0
    recognised_source_count: int = 0
    reactivated_source_count: int = 0
    reclassified_source_count: int = 0

class TextMasterScanService:
    """Compares supplied source records without writing to the source system."""
    def __init__(self, database, similarity_threshold: float = SIMILARITY_THRESHOLD):
        if not 0.0 <= similarity_threshold <= 1.0:
            raise ValueError("Similarity threshold must be between 0 and 1.")
        self.database = database
        self.master = TextMasterRepository(database)
        self.staging = TextMasterScanRepository(database)
        self.similarity_threshold = similarity_threshold

    @staticmethod
    def _category(value) -> TextCategory:
        return value if isinstance(value, TextCategory) else TextCategory(value)

    @staticmethod
    def _identity(record: TextSourceRecord):
        return (
            record.source_system.strip(), record.series_id.strip(),
            record.source_entity_type.strip(), record.source_entity_id.strip(),
            record.source_field.strip(),
        )

    @staticmethod
    def _occurrence_key(identity) -> str:
        payload = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _validate(self, record, index):
        if not isinstance(record, TextSourceRecord):
            return None, TextScanInputIssue(index, "Expected a TextSourceRecord.")
        try:
            category = self._category(record.category)
        except (TypeError, ValueError):
            return None, TextScanInputIssue(index, f"Unsupported text category: {record.category!r}.")
        text = record.source_text.strip() if isinstance(record.source_text, str) else ""
        if not text:
            return None, TextScanInputIssue(index, "Source text is empty or is not a string.")
        identity_values = (
            record.source_system, record.series_id, record.source_entity_type,
            record.source_entity_id, record.source_field,
        )
        if any(not isinstance(value, str) or not value.strip() for value in identity_values):
            return None, TextScanInputIssue(index, "Source system, series, entity type, entity ID, and field are required.")
        identity = self._identity(record)
        context = record.source_context if isinstance(record.source_context, dict) else {}
        try:
            context = json.loads(json.dumps(context, ensure_ascii=False))
        except (TypeError, ValueError):
            return None, TextScanInputIssue(index, "Source traceability context must contain JSON-compatible values.")
        return {
            "record": record, "category": category, "source_text": text,
            "identity": identity, "source_occurrence_key": self._occurrence_key(identity),
            "source_context": context,
        }, None

    def _suggestions(self, category, source_text, approved_cache):
        candidates = approved_cache.get(category.value, ())
        scored = []
        needle = source_text.casefold()
        for entry in candidates:
            candidate = entry.english_text.casefold()
            if not candidate:
                continue
            # A length-ratio upper bound avoids expensive sequence comparisons
            # for candidates that cannot possibly reach the configured score.
            if (2 * min(len(needle), len(candidate)) / (len(needle) + len(candidate))) < self.similarity_threshold:
                continue
            matcher = SequenceMatcher(None, needle, candidate, autojunk=True)
            if matcher.real_quick_ratio() < self.similarity_threshold:
                continue
            if matcher.quick_ratio() < self.similarity_threshold:
                continue
            score = matcher.ratio()
            if score >= self.similarity_threshold:
                scored.append({
                    "master_text_id": entry.master_text_id,
                    "english_text": entry.english_text,
                    "similarity": round(score, 4),
                })
        scored.sort(key=lambda item: (-item["similarity"], item["english_text"].casefold()))
        return scored[:MAX_SUGGESTIONS]

    def scan(self, records: Iterable[TextSourceRecord], *, mode: str = "full",
             scope: dict | None = None, progress=None):
        if mode not in {"full", "incremental"}:
            raise ValueError("Scan mode must be 'full' or 'incremental'.")
        prepared, issues, seen_identity = [], [], {}
        for index, record in enumerate(records, start=1):
            item, issue = self._validate(record, index)
            if issue is not None:
                issues.append(issue)
                continue
            key = item["source_occurrence_key"]
            signature = (item["category"].value, item["source_text"])
            if key in seen_identity:
                message = (
                    "The same source occurrence was supplied with conflicting text or category."
                    if seen_identity[key] != signature
                    else "Duplicate source occurrence in this scan was ignored."
                )
                issues.append(TextScanInputIssue(index, message))
                continue
            seen_identity[key] = signature
            prepared.append(item)
        seen_keys = {item["source_occurrence_key"] for item in prepared}

        # Build in-memory indexes once. A multi-series scan can contain tens of
        # thousands of source records; opening several SQLite connections per
        # record would make the scan needlessly slow.
        master_entries = self.master.list_entries()
        master_by_id = {entry.master_text_id: entry for entry in master_entries}
        master_by_key = {
            (entry.category.value, entry.english_text): entry
            for entry in master_entries
        }
        approved_by_key = {
            (entry.category.value, entry.english_text): entry
            for entry in master_entries
            if entry.status is TextMasterStatus.APPROVED
        }
        approved_cache = {category.value: [] for category in TextCategory}
        for entry in master_entries:
            if entry.status is TextMasterStatus.APPROVED:
                approved_cache[entry.category.value].append(entry)

        existing_by_identity = {
            (
                row["source_system"], row["series_id"], row["source_entity_type"],
                row["source_entity_id"], row["source_field"],
            ): row
            for row in self.staging.list_occurrences()
        }
        observations = self.staging.list_observations()
        latest_staging = self.staging.latest_staging_by_key()
        suggestion_cache = {}
        staged_rows = []
        observation_updates = []
        new_n = changed_n = recognised_n = reactivated_n = 0
        new_signatures = {}
        unchanged_source_count = 0
        unchanged_occurrence_ids = []
        counts = {"exact_match": 0, "new_candidate": 0, "possible_standardisation": 0, "conflict": 0}
        for index, item in enumerate(prepared, start=1):
            if progress is not None and (index == 1 or index % 250 == 0 or index == len(prepared)):
                progress("Comparing OCD text records against Text Master", index, len(prepared))
            record, category, text = item["record"], item["category"], item["source_text"]
            existing = existing_by_identity.get(item["identity"])
            exact = approved_by_key.get((category.value, text))
            matched_id, suggestions = None, []
            review_status = "pending"
            mapped_master = None
            existing_context = {}
            if existing is not None:
                try:
                    existing_context = json.loads(existing.get("source_context_json") or "{}")
                except (TypeError, ValueError):
                    existing_context = {}
            source_metadata_unchanged = existing_context == item["source_context"]

            # --- source-record reconciliation (independent of Text Master review) ---
            key = item["source_occurrence_key"]
            prior = observations.get(key)
            if prior is not None:
                try:
                    prior_context = json.loads(prior.get("source_context_json") or "{}")
                except (TypeError, ValueError):
                    prior_context = {}
                prior_state = {
                    "source_text": prior["source_text"], "category": prior["category"],
                    "source_context": prior_context, "is_active": int(prior["is_active"]),
                }
            elif existing is not None:
                # Legacy mapping created before the ledger existed: adopt it as baseline.
                legacy_master = master_by_id.get(existing["master_text_id"])
                prior_state = {
                    "source_text": existing["source_text"],
                    "category": legacy_master.category.value if legacy_master else category.value,
                    "source_context": existing_context,
                    "is_active": int(existing.get("is_active", 1)),
                }
            else:
                prior_state = None
            after_state = {
                "source_text": text, "category": category.value,
                "source_context": item["source_context"], "is_active": 1,
            }
            if prior_state is None:
                kind = "new"
                new_n += 1
                new_signatures[(
                    record.series_id.strip(), record.source_entity_type.strip(),
                    record.source_entity_id.strip().split(":", 1)[-1],
                )] = category.value
            elif any(prior_state[name] != after_state[name]
                     for name in ("source_text", "category", "source_context")):
                kind = "changed"
                changed_n += 1
            else:
                kind = "recognised"
                recognised_n += 1
            reactivated = prior_state is not None and not prior_state["is_active"]
            if reactivated:
                reactivated_n += 1
            observation_updates.append({
                "source_occurrence_key": key, "kind": kind, "reactivated": reactivated,
                "before": prior_state, "after": after_state,
                "row": {
                    "source_system": record.source_system.strip(),
                    "manufacturer": record.manufacturer.strip() if isinstance(record.manufacturer, str) else "",
                    "series_id": record.series_id.strip(),
                    "series_name": record.series_name.strip() if isinstance(record.series_name, str) else "",
                    "source_entity_type": record.source_entity_type.strip(),
                    "source_entity_id": record.source_entity_id.strip(),
                    "source_field": record.source_field.strip(),
                    "category": category.value, "source_text": text,
                    "source_context_json": json.dumps(
                        item["source_context"], ensure_ascii=False, sort_keys=True),
                },
            })
            if existing is not None and existing["source_text"] == text:
                mapped_master = master_by_id.get(existing["master_text_id"])
            if (
                mapped_master is not None
                and mapped_master.category is category
                and mapped_master.status is TextMasterStatus.APPROVED
                and exact is not None
                and exact.master_text_id != mapped_master.master_text_id
            ):
                classification, matched_id = "conflict", mapped_master.master_text_id
            elif (
                mapped_master is not None
                and mapped_master.category is category
                and mapped_master.status is TextMasterStatus.APPROVED
            ):
                matched_id = mapped_master.master_text_id
                if mapped_master.english_text == text:
                    classification = "exact_match"
                else:
                    classification = "possible_standardisation"
                    score = SequenceMatcher(None, text.casefold(), mapped_master.english_text.casefold()).ratio()
                    suggestions = [{
                        "master_text_id": mapped_master.master_text_id,
                        "english_text": mapped_master.english_text,
                        "similarity": round(score, 4),
                    }]
                review_status = "mapped"
                if existing is not None and not source_metadata_unchanged:
                    review_status = "pending"
                if source_metadata_unchanged:
                    unchanged_occurrence_ids.append(existing["source_occurrence_id"])
                    if mode == "incremental":
                        unchanged_source_count += 1
                        continue
            elif (
                mapped_master is not None
                and mapped_master.category is category
                and mapped_master.status is TextMasterStatus.DRAFT
                and mapped_master.english_text == text
            ):
                # Preserve an explicitly approved source-to-Draft mapping only
                # while the Draft still represents the exact source wording.
                classification, matched_id = "new_candidate", mapped_master.master_text_id
                review_status = "draft_created"
                if existing is not None and not source_metadata_unchanged:
                    review_status = "pending"
                if source_metadata_unchanged:
                    unchanged_occurrence_ids.append(existing["source_occurrence_id"])
                    if mode == "incremental":
                        unchanged_source_count += 1
                        continue
            elif exact is not None:
                if existing is not None and existing["master_text_id"] != exact.master_text_id:
                    classification, matched_id = "conflict", existing["master_text_id"]
                else:
                    classification, matched_id = "exact_match", exact.master_text_id
            elif existing is not None:
                classification, matched_id = "conflict", existing["master_text_id"]
            else:
                non_approved = master_by_key.get((category.value, text))
                if non_approved is not None and non_approved.status is TextMasterStatus.DRAFT:
                    # Reuse is still a human decision: expose the existing Draft
                    # as a candidate rather than silently mapping the occurrence.
                    classification, matched_id = "new_candidate", non_approved.master_text_id
                    suggestions = [{
                        "master_text_id": non_approved.master_text_id,
                        "english_text": non_approved.english_text,
                        "similarity": 1.0,
                        "status": "draft",
                    }]
                elif non_approved is not None:
                    classification, matched_id = "conflict", non_approved.master_text_id
                else:
                    suggestion_key = (category.value, text)
                    if suggestion_key not in suggestion_cache:
                        suggestion_cache[suggestion_key] = self._suggestions(
                            category, text, approved_cache
                        )
                    suggestions = suggestion_cache[suggestion_key]
                    classification = "possible_standardisation" if suggestions else "new_candidate"
            if mode == "incremental" and existing is None and kind == "recognised":
                # Unmapped but already seen, unchanged, and awaiting (or declined by) a
                # reviewer: do not queue a duplicate candidate. Exact matches are always
                # re-queued so they can still be linked, and so is any candidate whose
                # Text Master outcome has since changed.
                last = latest_staging.get(key)
                if last is not None and last["source_text"] == text and last["category"] == category.value and (
                    last["review_status"] == "rejected"
                    or (
                        last["review_status"] == "pending"
                        and classification != "exact_match"
                        and last["classification"] == classification
                        and last["matched_master_text_id"] == matched_id
                    )
                ):
                    unchanged_source_count += 1
                    continue
            counts[classification] += 1
            staged_rows.append({
                "staging_id": str(uuid.uuid4()),
                "source_occurrence_key": item["source_occurrence_key"],
                "source_system": record.source_system.strip(),
                "manufacturer": record.manufacturer.strip() if isinstance(record.manufacturer, str) else "",
                "series_id": record.series_id.strip(),
                "series_name": record.series_name.strip() if isinstance(record.series_name, str) else "",
                "source_entity_type": record.source_entity_type.strip(),
                "source_entity_id": record.source_entity_id.strip(),
                "source_field": record.source_field.strip(),
                "source_context": item["source_context"],
                "category": category.value, "source_text": text,
                "classification": classification, "matched_master_text_id": matched_id,
                "suggestions": suggestions, "review_status": review_status,
            })
        selected_series = {
            str(item.get("series_id") or "").strip()
            for item in (scope or {}).get("series", [])
            if isinstance(item, dict) and str(item.get("series_id") or "").strip()
        }
        single_series = str((scope or {}).get("series_id") or "").strip()
        if single_series:
            selected_series.add(single_series)
        source_system = str((scope or {}).get("source_system") or "").strip()
        removed_occurrence_ids = []
        removed_keys = set()
        reclassified = {}
        if (
            selected_series and source_system and not issues
            and (scope or {}).get("allow_removals", True)
        ):
            for identity, occurrence in existing_by_identity.items():
                key = self._occurrence_key(identity)
                if (
                    identity[0] == source_system
                    and identity[1] in selected_series
                    and bool(occurrence.get("is_active", 1))
                    and key not in seen_keys
                ):
                    removed_occurrence_ids.append(occurrence["source_occurrence_id"])
                    removed_keys.add(key)
            for key, observation in observations.items():
                if (
                    observation["source_system"] == source_system
                    and observation["series_id"] in selected_series
                    and int(observation["is_active"])
                    and key not in seen_keys
                ):
                    removed_keys.add(key)
            for key in removed_keys:
                observation = observations.get(key)
                if observation is None:
                    continue
                signature = (
                    observation["series_id"], observation["source_entity_type"],
                    observation["source_entity_id"].split(":", 1)[-1],
                )
                new_category = new_signatures.get(signature)
                if new_category and new_category != observation["category"]:
                    reclassified[key] = new_category

        summary = {
            "scanned_count": len(prepared),
            "staged_count": len(staged_rows),
            "unchanged_source_count": unchanged_source_count,
            "removed_source_count": len(removed_keys),
            "new_source_count": new_n,
            "changed_source_count": changed_n,
            "recognised_source_count": recognised_n,
            "reactivated_source_count": reactivated_n,
            "reclassified_source_count": len(reclassified),
            "exact_match_count": counts["exact_match"],
            "new_candidate_count": counts["new_candidate"],
            "standardisation_suggestion_count": counts["possible_standardisation"],
            "conflict_count": counts["conflict"],
            "input_issue_count": len(issues),
            "input_issues": [
                {"record_index": issue.record_index, "message": issue.message}
                for issue in issues
            ],
        }
        run_id = self.staging.save_scan(
            mode, scope or {}, staged_rows, summary,
            unchanged_occurrence_ids=unchanged_occurrence_ids,
            removed_occurrence_ids=removed_occurrence_ids,
            observations=observation_updates,
            removed_observation_keys=sorted(removed_keys),
            reclassified=reclassified,
        )
        return TextScanResult(
            refresh_run_id=run_id,
            scanned_count=len(prepared),
            staged_count=len(staged_rows),
            unchanged_source_count=unchanged_source_count,
            removed_source_count=len(removed_keys),
            exact_match_count=counts["exact_match"],
            new_candidate_count=counts["new_candidate"],
            standardisation_suggestion_count=counts["possible_standardisation"],
            conflict_count=counts["conflict"],
            input_issues=tuple(issues),
            new_source_count=new_n,
            changed_source_count=changed_n,
            recognised_source_count=recognised_n,
            reactivated_source_count=reactivated_n,
            reclassified_source_count=len(reclassified),
        )

    def scan_snapshot(self, snapshot, *, mode: str = "full"):
        """Extract the four supported English text categories from a Snapshot read-only."""
        from data_centre.domains.text_master.snapshot_adapter import records_from_snapshot
        records, scope = records_from_snapshot(snapshot)
        return self.scan(records, mode=mode, scope=scope)

    def scan_snapshots(self, snapshots: Iterable, *, mode: str = "full") -> TextScanResult:
        """Scan several product-series Snapshots into one shared Text Master run.

        Each Snapshot is read through the same read-only adapter used by
        ``scan_snapshot``. A single run records the complete series scope, while
        source occurrence identity remains series-aware. Repeating a series in
        one batch is rejected so accidental duplicate inputs cannot inflate
        counts or create misleading staging rows.
        """
        from data_centre.domains.text_master.snapshot_adapter import records_from_snapshot

        snapshot_list = list(snapshots)
        if not snapshot_list:
            raise ValueError("At least one loaded product-series Snapshot is required.")

        combined_records = []
        series_scopes = []
        seen_series = set()
        for index, snapshot in enumerate(snapshot_list, start=1):
            records, scope = records_from_snapshot(snapshot)
            source_system = str(scope.get("source_system") or "").strip()
            series_id = str(scope.get("series_id") or "").strip()
            if not source_system or not series_id:
                raise ValueError(
                    f"Snapshot {index} does not have a reliable source-system and series ID."
                )
            identity = (source_system, series_id)
            if identity in seen_series:
                raise ValueError(
                    f"Duplicate product series in this batch: {source_system} / {series_id}."
                )
            seen_series.add(identity)
            series_scopes.append(scope)
            combined_records.extend(records)

        source_systems = {
            str(item.get("source_system") or "").strip()
            for item in series_scopes
            if str(item.get("source_system") or "").strip()
        }
        scope = {
            "series_count": len(series_scopes),
            "source_system": next(iter(source_systems)) if len(source_systems) == 1 else "",
            "series": series_scopes,
        }
        return self.scan(combined_records, mode=mode, scope=scope)

    def list_runs(self, limit: int = 100):
        return self.staging.list_runs(limit)

    def list_staging(self, refresh_run_id: str, limit: int = 500, offset: int = 0):
        return self.staging.list_staging(refresh_run_id, limit=limit, offset=offset)

    def count_staging(self, refresh_run_id: str):
        return self.staging.count_staging(refresh_run_id)

    def get_staging(self, staging_id: str):
        return self.staging.get_staging(staging_id)

    def apply_exact_matches(self, refresh_run_id: str, actor: str = "Text Master Scan") -> int:
        """Atomically map all pending exact matches in a refresh run."""
        return self.staging.apply_exact_matches(refresh_run_id, actor)

    def approve_standardisation(self, staging_id: str, master_text_id: str,
                                actor: str = "Text Master Reviewer"):
        stage = self.staging.get_staging(staging_id)
        if stage is None:
            raise ValueError(f"Scan staging row not found: {staging_id}")
        if stage["classification"] != "possible_standardisation":
            raise ValueError("Only standardisation suggestions can be approved through this action.")
        target = self.master.get(master_text_id)
        if target is None or target.status is not TextMasterStatus.APPROVED:
            raise ValueError("The selected target must be an approved Text Master entry.")
        return self.staging.apply_mapping(staging_id, master_text_id, actor)

    def resolve_conflict(self, staging_id: str, master_text_id: str,
                         actor: str = "Text Master Reviewer"):
        """Resolve a source/master mapping conflict through explicit reviewer choice."""
        stage = self.staging.get_staging(staging_id)
        if stage is None:
            raise ValueError(f"Scan staging row not found: {staging_id}")
        if stage["classification"] != "conflict":
            raise ValueError("Only conflict rows can be resolved through this action.")
        target = self.master.get(master_text_id)
        if target is None or target.status is not TextMasterStatus.APPROVED:
            raise ValueError("The selected target must be an approved Text Master entry.")
        return self.staging.apply_mapping(staging_id, master_text_id, actor)

    def create_draft_from_candidate(self, staging_id: str, actor: str = "Text Master Reviewer") -> str:
        stage = self.staging.get_staging(staging_id)
        if stage is None:
            raise ValueError(f"Scan staging row not found: {staging_id}")
        if stage["classification"] not in {
            "new_candidate", "possible_standardisation", "conflict"
        }:
            raise ValueError(
                "Only candidates, suggestions, or eligible conflicts can create or reuse a Draft."
            )
        return self.staging.create_draft_from_stage(staging_id, actor)

    def reject(self, staging_id: str, actor: str = "Text Master Reviewer") -> None:
        self.staging.reject(staging_id, actor)
