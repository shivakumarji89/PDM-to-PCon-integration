"""Maintenance-only PDM ↔ released-MDB article alignment.

In Maintenance the released MDB is the authority for the Base Article boundary.
Every released MDB article (``tCOMd_Article``) is a base article, so:

    PDM article
        → its released MDB base article (code begins the PDM article number)
        → base length = len(MDB base article code)
        → PDM ``base_length_overrides[article.code]``
          (the same input Development's manual Articles boundary uses)
        → unchanged PDM engine ``materialize_article_sets``

``align()`` uses the same resolver, so for every resolved article
``base_code == pdm_code[:len(mdb_code)]``. Development never calls this service
and keeps PDM's own ``article_prefix_length`` behaviour.
"""
from __future__ import annotations

from models.maintenance_snapshot import (
    MaintenanceAlignment,
    MaintenanceArticleRelation,
    MaintenanceBaseRule,
    MaintenanceSnapshot,
)
from services.base_service import BaseService


class MaintenanceAlignmentService(BaseService):
    """Align Maintenance PDM articles against released MDB base articles."""

    _SESSION = "maintenance_base_length_overrides"

    def prepare_pdm_scope(self, pdm_snapshot, mdb_import_snapshot) -> int:
        """Feed released-MDB base lengths into the existing PDM engine.

        Writes the MDB base lengths into ``base_length_overrides`` and re-runs
        the unchanged Development reduction engine (``materialize_article_sets``,
        also run by PDMService during loading) so the Article Sets use them.

        The overlay is transient: the pre-scope overrides are kept on the
        snapshot's runtime-only ``base_length_overrides_original`` marker (so no
        serializer ever writes the overlay) and restored by
        :meth:`restore_pdm_scope`.
        """
        session = self.context.workflow_session(self._SESSION)
        new_scope = (
            session.get("pdm_snapshot") is not pdm_snapshot
            or session.get("mdb_import_snapshot") is not mdb_import_snapshot
        )
        if new_scope:
            self.restore_pdm_scope()
            session = self.context.workflow_session(self._SESSION)
            session["pdm_snapshot"] = pdm_snapshot
            session["mdb_import_snapshot"] = mdb_import_snapshot
            session["original_overrides"] = dict(
                getattr(pdm_snapshot, "base_length_overrides", {}) or {}
            )
            # Capture pre-Maintenance member reductions before the Article Set
            # engine materialises the MDB overlay. Otherwise restore would
            # preserve the intermediate set-level reduction, not the user's
            # original PDM/Development reduction.
            session["reduced"] = {
                str(member.id): (None, member.reduced_article or "")
                for family in pdm_snapshot.engineering.families
                for member in family.members
            }
            session["reduction_signature"] = None
            # Marker first: classification must already see the scope when the
            # overlay is materialised.
            pdm_snapshot.base_length_overrides_original = dict(
                session["original_overrides"]
            )

        # Rebuild the transient overlay from the original project overrides on
        # every pass. This removes stale MDB lengths when the repository mapping
        # changes and lets current MDB/manual values be applied afresh.
        pdm_snapshot.base_length_overrides = dict(session.get("original_overrides", {}))
        applied = self.apply_released_mdb_base_lengths(pdm_snapshot, mdb_import_snapshot)
        manual_overrides = getattr(pdm_snapshot, "manual_base_length_overrides", {}) or {}
        active_codes = {
            str(article.code or "").strip()
            for article in pdm_snapshot.articles
            if str(article.code or "").strip()
        }
        has_manual_overrides = any(
            str(code or "").strip() in active_codes
            for code in manual_overrides
        )
        if applied or has_manual_overrides:
            # Keep a scope even when a saved manual length happens to equal the
            # current MDB value (or has no MDB match). ensure_pdm_scope still
            # needs the session to apply and track that explicit user boundary.
            self.context.engineering_reduction_service.materialize_article_sets(pdm_snapshot)
        elif new_scope:
            pdm_snapshot.base_length_overrides_original = None
            pdm_snapshot.scope_reduced_articles = {}
            self.context.clear_workflow_session(self._SESSION)
        return applied

    def record_manual_base_length_override(
        self, snapshot, article_code: str, value: int | None
    ) -> bool:
        """Persist an explicit user edit independently from the Maintenance overlay.

        base_length_overrides is temporarily replaced by released-MDB lengths
        while Maintenance is active. Keep explicit user decisions in their own
        serialized map so they survive Save/Open and are reapplied after the
        transient MDB overlay is rebuilt.
        """
        code = str(article_code or "").strip()
        if snapshot is None or not code:
            return False

        manual = dict(getattr(snapshot, "manual_base_length_overrides", {}) or {})
        if value is None:
            manual.pop(code, None)
        else:
            manual[code] = max(0, int(value))
        snapshot.manual_base_length_overrides = manual

        live_overrides = dict(getattr(snapshot, "base_length_overrides", {}) or {})
        if value is None:
            live_overrides.pop(code, None)
        else:
            live_overrides[code] = max(0, int(value))
        snapshot.base_length_overrides = live_overrides

        # Keep the durable/base view in sync as well. While a Maintenance scope
        # is active, the serializer writes this baseline rather than the live
        # MDB overlay, and restore_pdm_scope returns to the same user decision.
        original = getattr(snapshot, "base_length_overrides_original", None)
        if original is not None:
            updated = dict(original)
            if value is None:
                updated.pop(code, None)
            else:
                updated[code] = max(0, int(value))
            snapshot.base_length_overrides_original = updated

            session = self.context.workflow_session(self._SESSION)
            if session.get("pdm_snapshot") is snapshot:
                session["original_overrides"] = dict(updated)
        return True

    def restore_pdm_scope(self) -> bool:
        """Restore the shared PDM overrides and reductions after Maintenance."""
        session = self.context.workflow_session(self._SESSION)
        pdm_snapshot = session.get("pdm_snapshot")
        if pdm_snapshot is None:
            return False

        pdm_snapshot.base_length_overrides = dict(session.get("original_overrides", {}))
        pdm_snapshot.base_length_overrides_original = None
        self._clear_scope_reductions(pdm_snapshot, session)
        pdm_snapshot.scope_reduced_articles = {}
        self.context.engineering_reduction_service.materialize_article_sets(pdm_snapshot)
        self.context.clear_workflow_session(self._SESSION)
        return True

    def ensure_pdm_scope(self, pdm_snapshot, mdb_import_snapshot, force: bool = False) -> int:
        """Prepare the scope and reduce every mapped PDM member to its MDB base.

        The single entry point every Maintenance page uses, so the overlay,
        Article Sets and member reductions never depend on which page opened
        first. Idempotent: reductions are re-derived only when the mapping
        (PDM/MDB identity, article set, resolved lengths) changes, so deliberate
        manual edits survive page refreshes; ``force`` re-derives regardless.
        Unmapped articles get no length (any earlier one is cleared). Source
        data is untouched: only derived ``reduced_article`` values are written,
        and every one is recorded so :meth:`restore_pdm_scope` can clear it.
        Returns the number of members whose reduction was (re)written.
        """
        if pdm_snapshot is None or mdb_import_snapshot is None:
            return 0
        self.prepare_pdm_scope(pdm_snapshot, mdb_import_snapshot)
        session = self.context.workflow_session(self._SESSION)
        if session.get("pdm_snapshot") is not pdm_snapshot:
            return 0  # nothing mapped: no scope, nothing to reduce
        lengths, unresolved = self.derived_base_lengths(pdm_snapshot, mdb_import_snapshot)
        # Manual user edits are persisted independently from the released-MDB
        # mapping. They must also drive member reductions, otherwise this
        # second-stage reducer would put the MDB length back after the overlay
        # correctly applied the saved manual value.
        manual_overrides = getattr(pdm_snapshot, "manual_base_length_overrides", {}) or {}
        if manual_overrides:
            for article in pdm_snapshot.articles:
                code = str(article.code or "").strip()
                if code in manual_overrides:
                    lengths[str(article.id)] = max(0, int(manual_overrides[code]))
        members = [
            member
            for family in pdm_snapshot.engineering.families
            for member in family.members
        ]
        signature = (
            id(pdm_snapshot), id(mdb_import_snapshot),
            frozenset(lengths.items()), tuple(unresolved), len(members),
        )
        if not force and session.get("reduction_signature") == signature:
            return 0
        session["reduction_signature"] = signature

        code_of = {str(a.id): str(a.code or "").strip() for a in pdm_snapshot.articles}
        service = self.context.engineering_member_service
        # member id -> (value the scope wrote, value before the scope first did)
        tracked: dict = session.setdefault("reduced", {})
        pdm_snapshot.scope_reduced_articles = tracked
        written = 0
        for member in members:
            length = lengths.get(str(member.article_id))
            # Mapped -> MDB base; unmapped -> no MDB length (stale one cleared).
            target = code_of.get(str(member.article_id), "")[:length] if length is not None else ""
            current = member.reduced_article or ""
            entry = tracked.get(member.id)
            previous = entry[1] if entry else current
            if current != target:
                service.set_reduced_article(member, target)
                written += 1
            if target != previous or entry:
                tracked[member.id] = (target, previous)
        return written

    @staticmethod
    def _clear_scope_reductions(pdm_snapshot, session) -> None:
        """Put back the pre-scope reductions (unless since edited by hand)."""
        tracked = session.get("reduced") or {}
        for family in pdm_snapshot.engineering.families:
            for member in family.members:
                entry = tracked.get(member.id)
                if entry and (member.reduced_article or "") == entry[0]:
                    member.reduced_article = entry[1]

    @classmethod
    def resolve_articles(cls, pdm_snapshot, mdb_import_snapshot) -> list[tuple]:
        """(article, released MDB base article | None, reason) per coded PDM article.

        The single place every Maintenance consumer (base-length overlay,
        alignment, Articles status) resolves PDM articles to MDB bases; it only
        calls :meth:`resolve_released_base`. Read-only: nothing is mutated.
        """
        if pdm_snapshot is None or mdb_import_snapshot is None:
            return []
        mdb_by_code = cls._mdb_by_code(mdb_import_snapshot)
        if not mdb_by_code:
            return []
        resolved = []
        for article in pdm_snapshot.articles:
            if not str(article.code or "").strip():
                continue
            mdb_article, reason = cls.resolve_released_base(article, mdb_by_code)
            resolved.append((article, mdb_article, reason))
        return resolved

    @classmethod
    def derived_base_lengths(cls, pdm_snapshot, mdb_import_snapshot):
        """Derived (never stored) Maintenance base lengths.

        Returns ``(lengths, unresolved)``: ``lengths`` maps ``str(article.id)``
        to ``len(MDB base code)`` for every unambiguously mapped PDM article;
        ``unresolved`` lists ``(article code, reason)`` for the rest, to which no
        length is applied.
        """
        lengths: dict[str, int] = {}
        unresolved: list[tuple[str, str]] = []
        for article, mdb_article, reason in cls.resolve_articles(
            pdm_snapshot, mdb_import_snapshot
        ):
            if mdb_article is None:
                unresolved.append((str(article.code).strip(), reason))
            else:
                lengths[str(article.id)] = len(str(mdb_article.code).strip())
        return lengths, unresolved

    @classmethod
    def apply_released_mdb_base_lengths(cls, pdm_snapshot, mdb_import_snapshot) -> int:
        """Set ``base_length_overrides[code] = len(released MDB base code)``.

        The MDB length wins over the PDM ``article_prefix_length`` and earlier
        non-manual overrides. Explicit user edits in
        ``manual_base_length_overrides`` are applied last and take precedence.
        Articles without a single released base remain unchanged unless the
        user has explicitly supplied a manual length.
        """
        if pdm_snapshot is None or mdb_import_snapshot is None:
            return 0

        overrides = dict(getattr(pdm_snapshot, "base_length_overrides", {}) or {})
        previous_overrides = dict(overrides)
        for article, mdb_article, _reason in cls.resolve_articles(
            pdm_snapshot, mdb_import_snapshot
        ):
            if mdb_article is None:
                continue
            code = str(article.code or "").strip()
            overrides[code] = len(str(mdb_article.code).strip())

        # Explicit user edits are durable project decisions. Apply them after
        # released-MDB defaults so reopening Maintenance cannot silently replace
        # a manually chosen length with the MDB-derived boundary.
        manual_overrides = getattr(pdm_snapshot, "manual_base_length_overrides", {}) or {}
        article_codes = {
            str(article.code or "").strip()
            for article in pdm_snapshot.articles
            if str(article.code or "").strip()
        }
        for code, value in manual_overrides.items():
            code = str(code or "").strip()
            if code not in article_codes or value is None:
                continue
            length = max(0, int(value))
            overrides[code] = length

        pdm_snapshot.base_length_overrides = overrides
        # Count changed article boundaries after precedence has been resolved,
        # not intermediate MDB/manual writes to the same article.
        return sum(
            1 for code in set(previous_overrides) | set(overrides)
            if previous_overrides.get(code) != overrides.get(code)
        )

    def align(self, state: MaintenanceSnapshot) -> MaintenanceAlignment:
        """Relate each Maintenance PDM article to its released MDB base article."""
        pdm = state.pdm_snapshot
        mdb = state.mdb_import_snapshot
        if pdm is None:
            state.clear_alignment()
            state.alignment.message = "Maintenance PDM snapshot is not loaded."
            return state.alignment
        if mdb is None:
            state.clear_alignment()
            state.alignment.message = "Maintenance MDB Import Snapshot is not loaded."
            return state.alignment

        rules = self._released_base_rules(mdb)
        if not rules:
            state.clear_alignment()
            state.alignment.message = "Released MDB contains no base articles."
            return state.alignment

        relations: list[MaintenanceArticleRelation] = []
        unresolved_ids: list[str] = []
        unresolved_codes: list[str] = []

        for article, mdb_article, reason in self.resolve_articles(pdm, mdb):
            code = str(article.code or "").strip()
            article_id = str(article.id or "").strip()
            if not article_id:
                continue
            if mdb_article is None:
                unresolved_ids.append(article_id)
                unresolved_codes.append(code)
                continue

            base_length = len(str(mdb_article.code).strip())
            relations.append(
                MaintenanceArticleRelation(
                    pdm_article_id=article_id,
                    pdm_article_code=code,
                    mdb_article_id=str(mdb_article.id or ""),
                    mdb_article_code=str(mdb_article.code or ""),
                    base_code=code[:base_length],
                    base_length=base_length,
                    reason=reason,
                )
            )

        state.alignment = MaintenanceAlignment(
            status="ALIGNED" if not unresolved_ids else "PARTIAL",
            base_rules=rules,
            relations=relations,
            unresolved_article_ids=unresolved_ids,
            unresolved_article_codes=unresolved_codes,
            message=(
                f"Aligned {len(relations):,} PDM article(s) to released MDB base articles."
                + (
                    f" {len(unresolved_ids):,} article(s) remain unresolved."
                    if unresolved_ids else ""
                )
            ),
        )
        return state.alignment

    @staticmethod
    def resolve_released_base(article, mdb_by_code) -> tuple[object | None, str]:
        """Return (released MDB base article or None, reason) for a PDM article.

        Candidates are the released base articles whose code begins the PDM
        article number (case-insensitive). One candidate is the base. When
        released bases nest (e.g. ``ABC`` and ``ABC123``), MDB data alone
        cannot say which one is correct, so nothing is guessed: PDM's
        ``article_prefix_length`` and ``base_length_overrides`` never decide
        the Maintenance base, and the article is left unresolved.
        """
        folded = str(article.code or "").strip().casefold()
        candidates = [mdb_by_code[base] for base in mdb_by_code if folded.startswith(base)]
        if not candidates:
            return None, "No released MDB base article begins this article number."
        if len(candidates) == 1:
            return candidates[0], "Released MDB base article."
        return None, "Ambiguous: several released MDB base articles begin this article number."

    @staticmethod
    def _mdb_by_code(mdb_import_snapshot) -> dict:
        return {
            str(article.code or "").strip().casefold(): article
            for article in mdb_import_snapshot.articles
            if str(article.code or "").strip()
        }

    @staticmethod
    def _released_base_rules(mdb_import_snapshot) -> list[MaintenanceBaseRule]:
        rules: list[MaintenanceBaseRule] = []
        seen: set[str] = set()
        for article in mdb_import_snapshot.articles:
            code = str(article.code or "").strip()
            if not code or code.casefold() in seen:
                continue
            seen.add(code.casefold())
            rules.append(MaintenanceBaseRule(base_code=code, base_length=len(code)))
        return rules
