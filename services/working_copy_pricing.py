"""Merge computed prices into the MDB working copy.

A computation holds one price per article / condition / currency, while an MDB
holds that identity once per price list (a list per year). So computed prices are
applied to one target list per currency: existing rows on it keep their
identity, list, rounding, validity and text link and only take the new value;
missing rows are added; rows on every other list are never touched.

The target lists follow the same rules as the Pricing MDB export
(``price_list_targets``). No Qt and no I/O.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Sequence

from models.price_list import PriceList
from models.price_record import PriceRecord
from models.text_block import TextBlock
from services.price_list_targets import DATE_MAX, computation_date, resolve_targets
from services.price_text_blocks import price_text_labels
from services.mdb_source_data import source_of
from services.working_copy_rebuild import filled_texts

#: ``workflow_state`` keys of the price list and version changes the exporters apply.
DEFAULT_LIST_KEY = "default_price_list"
VERSION_KEY = "product_version"

#: Differences below this are the same stored (Access currency) value.
_TOLERANCE = 0.00005


@dataclass
class PriceMergeResult:
    added: list[PriceRecord] = field(default_factory=list)
    changed: list[tuple[PriceRecord, float]] = field(default_factory=list)
    unchanged: int = 0
    new_texts: list[str] = field(default_factory=list)
    new_lists: list[PriceList] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def modified(self) -> bool:
        return bool(self.added or self.changed or self.new_lists)


def price_list_rows(snapshot: Any) -> list[dict[str, Any]]:
    """The working copy's price lists in ``tCOMd_PriceList2`` shape."""
    return [{
        "com_PriceListID": item.id,
        "com_PriceListLabel": item.label,
        "sys_ISOCurrencyCode": item.currency,
        "com_PriceValidFrom": item.date_from,
        "com_PriceValidTo": item.date_to,
    } for item in snapshot.price_lists]


def _identity(record: PriceRecord) -> tuple:
    condition = " ".join((record.variant_condition or "").split()).casefold()
    if record.is_global:
        # A global price's level is not part of it (MDB rows carry 'X', computed none).
        return True, "", condition, ""
    return False, (record.article_code or "").casefold(), condition, (record.level or "B").upper()


def _sample(names: Sequence[str]) -> str:
    unique = list(dict.fromkeys(names))
    more = f" (+{len(unique) - 8} more)" if len(unique) > 8 else ""
    return ", ".join(unique[:8]) + more


def merge_computed_prices(
    snapshot: Any, computed: Sequence[PriceRecord], names: dict[str, str],
    linked_ids: set[str] | None = None, requested: Sequence[str] = (),
    option_names: dict[str, str] | None = None,
) -> PriceMergeResult:
    """Apply ``computed`` to ``snapshot`` (the working copy), in place.

    ``names`` is ``{currency: target list name}``. Nothing is changed when any
    target is invalid (``error`` is set).
    """
    result = PriceMergeResult()
    day = computation_date(computed)
    by_currency: dict[str, list[PriceRecord]] = {}
    for record in computed:
        by_currency.setdefault((record.currency or "").strip().upper(), []).append(record)
    empty = [c for c in dict.fromkeys(str(c).upper() for c in requested) if c and c not in by_currency]
    if empty:
        result.notes.append(
            "No price was returned for " + ", ".join(empty) + ": existing rows are unchanged.")
    if not by_currency:
        return result
    plans = resolve_targets(
        {c: names.get(c, "") for c in by_currency}, price_list_rows(snapshot),
        set(linked_ids or ()), day)
    errors = [f"{ccy}: {e}" for ccy, plan in plans.items() for e in plan.errors]
    if errors:
        result.error = " ".join(errors)
        return result

    used = [int(p.id) for p in snapshot.price_lists if str(p.id).isdigit()]
    next_id = max(used, default=0) + 1
    articles = {str(a.code).casefold(): str(a.code) for a in snapshot.articles if a.code}
    not_in_mdb: list[str] = []
    zero: list[str] = []
    conflicting: list[str] = []
    textless = 0
    kept = 0
    for currency, records in by_currency.items():
        plan = plans[currency]
        if plan.action == "create":
            target = PriceList(id=str(next_id), label=plan.name.upper(), currency=currency,
                               date_from=day, date_to=DATE_MAX)
            next_id += 1
            snapshot.price_lists.append(target)
            result.new_lists.append(target)
        else:
            target = next(p for p in snapshot.price_lists if str(p.id) == str(plan.list_id))
        existing: dict[tuple, list[PriceRecord]] = {}
        for record in snapshot.price_records:
            if str(record.price_list_id) == str(target.id):
                existing.setdefault(_identity(record), []).append(record)
        seen: dict[tuple, float] = {}
        for new in records:
            key = _identity(new)
            label = new.variant_condition if new.is_global else new.article_code + new.variant_condition
            if key in seen:
                if abs(seen[key] - new.value) > _TOLERANCE:
                    conflicting.append(label)
                continue
            seen[key] = new.value
            rows = existing.get(key)
            if new.value == 0:
                zero.append(label)
                continue
            if rows:
                for row in rows:
                    if abs(row.value - new.value) > _TOLERANCE:
                        result.changed.append((row, row.value))
                        row.value = new.value
                    else:
                        result.unchanged += 1
                continue
            article = "" if new.is_global else articles.get((new.article_code or "").casefold())
            if article is None:
                not_in_mdb.append(new.article_code)
                continue
            added = replace(
                new, article_code=article, level="X" if new.is_global else new.level,
                price_list_id=str(target.id), valid_from=target.date_from, valid_to=target.date_to)
            if added.is_global:
                _ensure_price_text(snapshot, added, option_names or {}, result)
            textless += int(not added.text_id and not added.is_global and added.level == "X")
            snapshot.price_records.append(added)
            result.added.append(added)
        kept += sum(len(rows) for key, rows in existing.items() if key not in seen)
        result.notes.append(
            f"{currency}: list '{target.label}'"
            + (" (new)" if plan.action == "create" else "") + ".")

    if kept:
        result.notes.append(f"{kept} existing row(s) on the target list(s) were not recomputed and are kept.")
    if not_in_mdb:
        result.notes.append(
            "NOT added, the base article is not in the MDB: " + _sample(not_in_mdb) + ".")
    if zero:
        result.notes.append(f"{len(zero)} zero price(s) ignored: " + _sample(zero) + ".")
    if conflicting:
        result.notes.append(
            "Computed twice with different values, first value used: " + _sample(conflicting) + ".")
    if textless:
        result.notes.append(f"{textless} new upcharge row(s) have no price text.")
    return result


def _ensure_price_text(snapshot: Any, record: PriceRecord, option_names: dict[str, str],
                       result: PriceMergeResult) -> None:
    """A ``price`` text block for a new global row, named as PDM names it."""
    product = getattr(snapshot, "product", None)
    name, english = price_text_labels(
        record.variant_condition, str(getattr(product, "code", "") or ""), option_names)
    blocks = getattr(snapshot, "text_blocks", None)
    if not name or blocks is None:
        return
    if any(b.type_code == "price" and str(b.name).casefold() == name.casefold() for b in blocks):
        return
    snapshot.text_blocks.append(TextBlock(name=name, type_code="price", en=english))
    filled_texts(snapshot).append(["price", name])
    result.new_texts.append(name)


# -- Price lists ---------------------------------------------------------------

def _previous_day(day: str) -> str:
    return (datetime.strptime(day, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")


def predecessor_candidates(snapshot: Any, new_list_id: str) -> list[PriceList]:
    """Open-ended lists of the same currency that start before ``new_list_id``."""
    new = next((p for p in snapshot.price_lists if str(p.id) == str(new_list_id)), None)
    if new is None:
        return []
    return [p for p in snapshot.price_lists
            if str(p.id) != str(new.id) and p.currency.upper() == new.currency.upper()
            and (p.label or "").strip().casefold() != "noprice"
            and (p.date_to or DATE_MAX) == DATE_MAX and (p.date_from or "") < new.date_from]


def end_price_list(snapshot: Any, list_id: str, new_list_id: str) -> str:
    """End ``list_id`` the day before ``new_list_id`` starts, rows included. Returns the date."""
    if str(list_id) not in {str(p.id) for p in predecessor_candidates(snapshot, new_list_id)}:
        raise ValueError(
            "Only an open-ended list of the same currency that starts earlier can be ended.")
    new = next(p for p in snapshot.price_lists if str(p.id) == str(new_list_id))
    old = next(p for p in snapshot.price_lists if str(p.id) == str(list_id))
    end = _previous_day(new.date_from)
    old.date_to = end
    for record in snapshot.price_records:
        if str(record.price_list_id) == str(old.id):
            record.valid_to = end
    return end


def set_default_price_list(snapshot: Any, list_id: str) -> None:
    """Make ``list_id`` the default of the distribution regions it is linked to."""
    if str(list_id) not in {str(p.id) for p in snapshot.price_lists}:
        raise ValueError("The price list is not in the working copy.")
    snapshot.workflow_state[DEFAULT_LIST_KEY] = {"id": str(list_id)}


# -- Product version -------------------------------------------------------------

def default_list_id(snapshot: Any) -> str:
    return str(((getattr(snapshot, "workflow_state", None) or {}).get(DEFAULT_LIST_KEY) or {}).get("id") or "")


def planned_version(snapshot: Any) -> str:
    """The version the user set (``""`` when the imported one stays)."""
    return str(((getattr(snapshot, "workflow_state", None) or {}).get(VERSION_KEY) or {}).get("value") or "")


_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def current_version(snapshot: Any) -> str:
    """The version the working copy will export (``""`` when the MDB has none)."""
    planned = planned_version(snapshot)
    if planned:
        return planned
    rows = source_of(snapshot).get("version") or []
    return ".".join(str(int(v)) for v in rows[0]) if rows and None not in rows[0] else ""


def set_product_version(snapshot: Any, version: str) -> None:
    if not _VERSION.match(version or ""):
        raise ValueError("Use the form Major.Minor.Build, e.g. 1.34.8.")
    snapshot.workflow_state[VERSION_KEY] = {"value": version}


def next_version(snapshot: Any) -> str:
    """The imported version with its build number raised by one (stable on repeats)."""
    rows = source_of(snapshot).get("version") or []
    if not rows or None in rows[0]:
        return ""
    major, minor, build = (int(v) for v in rows[0])
    return f"{major}.{minor}.{build + 1}"
