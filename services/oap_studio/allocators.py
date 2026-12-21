"""Identifier allocation: internal article uids and OAP table identifiers.

Neither allocator rewrites a name silently. Internal uids are never written to OAP tables.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from models.oap_studio.model import (ArticleUid, Finding, Severity, SourceKey, canonical_key, uid_for)

_LEGAL = re.compile(r"^[A-Za-z0-9_-]+$")
_ILLEGAL_RUN = re.compile(r"[^A-Za-z0-9_-]")
_SPECIAL = {"ß": "ss", "ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "æ": "ae", "ø": "o"}

#: OAP identifier prefixes per role (observed in golden outputs; the interactor/action kinds are used from M2).
PREFIXES = {
    "type": "OAP_", "interactor": "IA_", "action": "AC_", "actionchoice": "ACH_", "actionlist": "ACL_",
    "createobj": "CO_", "propchange": "PC_", "propedit": "PE_", "propedit_prop": "PE_PR_",
    "propedit_class": "PE_CL_", "dimchange": "DC_", "extmedia": "XM_", "message": "MSG_", "text": "TXT_",
    "image": "IMG_", "numtripel": "NT_", "objectbase": "OB_",
}


class UidCollisionError(RuntimeError):
    """Two different source keys produced the same 64-bit uid. Defect, never resolved by suffixing."""
    code = "OAP-UID-HASH"


class UidAllocator:
    """Deterministic internal ids: ``<ocd|mt>-`` plus 16 hex of sha256 of the canonical key."""

    def __init__(self) -> None:
        self._owner: dict[ArticleUid, str] = {}

    def allocate(self, key: SourceKey) -> ArticleUid:
        uid, canonical = uid_for(key), canonical_key(key)
        known = self._owner.setdefault(uid, canonical)
        if known != canonical:
            raise UidCollisionError(f"uid {uid} is produced by two different keys")
        return uid

    def is_known(self, key: SourceKey) -> bool:
        return uid_for(key) in self._owner


def suggest_legal(name: str) -> str:
    """Suggested replacement for a name with illegal characters. Advice only, never applied automatically."""
    text = "".join(_SPECIAL.get(c, c) for c in name.strip())
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return _ILLEGAL_RUN.sub("_", text)


def illegal_characters(name: str) -> list[str]:
    seen: list[str] = []
    for ch in name:
        if not _LEGAL.match(ch) and ch not in seen:
            seen.append(ch)
    return seen


@dataclass(frozen=True)
class AllocationResult:
    oap_id: str | None
    findings: tuple[Finding, ...] = ()

    @property
    def ok(self) -> bool:
        return self.oap_id is not None


@dataclass
class OapIdAllocator:
    """Allocates OAP identifiers per table. Uniqueness is case-insensitive (spec 3.2)."""

    _tables: dict[str, dict[str, tuple[str, str]]] = field(default_factory=dict)  # table -> folded -> (id, owner)

    def restore(self, table: str, oap_id: str, owner: str) -> None:
        """Re-register an already allocated id (used when a saved design is loaded). No checks are made: the ids
        were validated when they were first allocated."""
        self._tables.setdefault(table, {})[oap_id.casefold()] = (oap_id, owner)

    def release(self, table: str, oap_id: str) -> None:
        """Forget an id (used when a design element is deleted)."""
        self._tables.get(table, {}).pop(oap_id.casefold(), None)

    def allocate(self, table: str, role: str, name: str, owner: str | None = None) -> AllocationResult:
        owner = owner if owner is not None else name
        where = (f"table:{table}", f"name:{name}")
        if not name or name != name.strip():
            return AllocationResult(None, (Finding(
                "OAP-ID-CHARS", Severity.ERROR, f"Name {name!r} is empty or has leading/trailing whitespace.",
                where, True, suggest_legal(name)),))
        bad = illegal_characters(name)
        if bad:
            return AllocationResult(None, (Finding(
                "OAP-ID-CHARS", Severity.ERROR,
                f"Name {name!r} contains characters not allowed in OAP identifiers: {' '.join(map(repr, bad))}.",
                where, True, suggest_legal(name)),))
        oap_id = PREFIXES[role] + name
        registry = self._tables.setdefault(table, {})
        folded = oap_id.casefold()
        existing = registry.get(folded)
        if existing is None:
            registry[folded] = (oap_id, owner)
            return AllocationResult(oap_id)
        existing_id, existing_owner = existing
        if existing_owner == owner and existing_id == oap_id:
            return AllocationResult(oap_id)                       # idempotent reuse by the same owner
        if existing_id == oap_id:
            return AllocationResult(None, (Finding(
                "OAP-ID-DUP", Severity.ERROR,
                f"{oap_id!r} is already used in {table} by {existing_owner!r}.", where, True),))
        return AllocationResult(None, (Finding(
            "OAP-ID-CASE", Severity.ERROR,
            f"{oap_id!r} differs only by case from {existing_id!r} in {table}.", where, True),))
