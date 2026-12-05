"""Comparison history, stored as plain dicts on ``snapshot.import_compare_history``.

The list is saved/restored with the project by ``snapshot_serialization`` (same persistence as the
other per-project Class Creation state). Statuses: Pending, Compared, Accepted, Cancelled,
Needs Review. Compared never implies Accepted; only an explicit confirm records Accepted.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict
from datetime import datetime

from models.import_compare import (
    H_ACCEPTED, H_CANCELLED, H_COMPARED, H_PENDING, H_REVIEW, MODE_ARTICLE, CompareRow,
)

_MAX_EVENTS = 50


def excel_hash(text: str) -> str:
    """Hash of the pasted data, insensitive to line-ending differences only."""
    return hashlib.sha256((text or "").replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()[:16]


def entry_key(mode: str, subject: str) -> str:
    return f"{mode}|{(subject or '').strip().casefold()}"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _history(snapshot) -> list[dict]:
    if getattr(snapshot, "import_compare_history", None) is None:
        snapshot.import_compare_history = []
    return snapshot.import_compare_history


def find(snapshot, key: str) -> dict | None:
    return next((e for e in _history(snapshot) if e.get("key") == key), None)


def _upsert(snapshot, key: str, mode: str, subject: str, base_name: str, text: str) -> tuple[dict, bool]:
    """-> (entry, data_changed). ``data_changed`` = the pasted Excel differs from the last stored one."""
    entry = find(snapshot, key)
    h = excel_hash(text)
    if entry is None:
        entry = {"key": key, "mode": mode, "subject": subject, "base_name": base_name,
                 "status": H_PENDING, "last_compared": "", "accepted_action": "",
                 "excel_hash": h, "excel_text": text, "rows": [], "events": []}
        _history(snapshot).append(entry)
        return entry, True
    changed = entry.get("excel_hash") != h
    entry.update(base_name=base_name or entry.get("base_name", ""), excel_hash=h, excel_text=text)
    return entry, changed


def _event(entry: dict, status: str, action: str = "") -> None:
    entry["events"].append({"time": _now(), "status": status, "action": action})
    del entry["events"][:-_MAX_EVENTS]


def record_pending(snapshot, mode: str, subject: str, base_name: str, text: str) -> dict:
    """Excel pasted and its target identified, not yet compared. Changed data makes an already
    compared/accepted/cancelled article eligible for comparison again."""
    key = entry_key(mode, subject)
    entry, changed = _upsert(snapshot, key, mode, subject, base_name, text)
    if changed and entry["status"] != H_PENDING:
        entry.update(status=H_PENDING, accepted_action="")
        _event(entry, H_PENDING)
    elif not entry["events"]:
        _event(entry, H_PENDING)
    return entry


def record_compared(snapshot, mode: str, subject: str, base_name: str, text: str,
                    rows: list[CompareRow], review: bool) -> dict:
    key = entry_key(mode, subject)
    entry, changed = _upsert(snapshot, key, mode, subject, base_name, text)
    was_accepted = entry["status"] == H_ACCEPTED and not changed
    entry["rows"] = [asdict(r) for r in rows]
    entry["last_compared"] = _now()
    if was_accepted:
        _event(entry, H_ACCEPTED, "re-compared (unchanged)")   # stays Accepted
        return entry
    entry["accepted_action"] = ""
    entry["status"] = H_REVIEW if review else H_COMPARED
    _event(entry, entry["status"])
    return entry


def record_accepted(snapshot, key: str, action: str) -> dict | None:
    entry = find(snapshot, key)
    if entry is not None:
        entry.update(status=H_ACCEPTED, accepted_action=action)
        _event(entry, H_ACCEPTED, action)
    return entry


def record_cancelled(snapshot, key: str) -> dict | None:
    """Cancel never records acceptance; a previously Accepted unchanged entry is left as it is."""
    entry = find(snapshot, key)
    if entry is not None and entry["status"] != H_ACCEPTED:
        entry.update(status=H_CANCELLED, accepted_action="")
        _event(entry, H_CANCELLED)
    return entry


def rows_of(entry: dict) -> list[CompareRow]:
    return [CompareRow(**r) for r in entry.get("rows", [])]


def table_rows(snapshot, base_codes: list[str] | None = None) -> list[dict]:
    """History table rows. With ``base_codes``, base articles that were never imported are
    appended as virtual Pending rows so completed and outstanding articles are visible together."""
    rows = [dict(e) for e in _history(snapshot)]
    if base_codes:
        seen = {e["subject"].casefold() for e in rows if e.get("mode") == MODE_ARTICLE}
        for base in base_codes:
            if base.casefold() not in seen:
                rows.append({"key": "", "mode": MODE_ARTICLE, "subject": base, "base_name": "",
                             "status": H_PENDING, "last_compared": "", "accepted_action": "",
                             "virtual": True})
    return rows
