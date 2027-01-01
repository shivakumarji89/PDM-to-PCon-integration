"""Price text blocks (``tCOMd_Text``, type ``price``) as PDM's pCon price update builds them.

Source of truth: ``PriceMaintenance.AddMissingGlobalPricingRecords`` (PDM). For
every global price (package, price list, variant condition) PDM

1. reads ``com_TextID`` from the existing ``tCOMd_GlobalPrice`` row, else
2. looks a text up by ``com_PackageId`` + ``com_TextName``, else
3. INSERTs ``tCOMd_Text (com_PackageId, com_TextTypeCode='price', com_TextName,
   <prefix>en/de/fr/nl/it ...)`` and re-reads its autonumber id,

and then INSERTs the global price with that ``com_TextID`` (level ``X``). The
article-price INSERT has no text column, so article prices never carry a text.
Existing links are never rewritten by the price-value update path.

This module holds the pure naming/schema rules so the exporter, the preview and
the UI agree on them.
"""
from __future__ import annotations

from typing import Any, Iterable

#: Languages PDM writes into a new price text, when the column exists.
LANGUAGES = ("en", "de", "fr", "nl", "it")

# Row-level text actions (shared vocabulary of export preview / result / UI).
ACTION_REUSE = "reuse"        # new price row links to a text already in the MDB
ACTION_CREATE = "create"      # new price row creates its text block
ACTION_LINK_NEW = "link_new"  # new price row links to a text created earlier this run
ACTION_PRESERVE = "preserve"  # existing price row keeps its existing text link
ACTION_UNLINKED = "unlinked"  # existing price row has no text link; left unchanged
ACTION_SKIP = "skip"          # new price row blocked: text mapping missing/ambiguous
ACTION_NONE = "none"          # no text operation applies (article prices)

ACTION_LABELS = {
    ACTION_REUSE: "Reuse existing text block",
    ACTION_CREATE: "Create new text block",
    ACTION_LINK_NEW: "Link to text block created in this export",
    ACTION_PRESERVE: "Preserve existing text reference",
    ACTION_UNLINKED: "Existing row has no text reference (unchanged)",
    ACTION_SKIP: "Skipped: text mapping missing or ambiguous",
    ACTION_NONE: "No text operation required",
}


def option_name_map(options: Iterable[Any]) -> dict[str, str]:
    """``{option_id: PDM option name}`` from a snapshot's options."""
    return {str(o.id): str(o.name or "") for o in (options or []) if getattr(o, "id", None) is not None}


def surcharge_option_ids(records: Iterable[Any]) -> set[str]:
    """Option ids referenced by surcharge (``ITEM <id>=<code>``) records.
    Derived from the variant condition, never from a fixed list."""
    ids: set[str] = set()
    for record in records or []:
        vc = getattr(record, "variant_condition", "") or ""
        if " " in vc and "=" in vc and vc.index(" ") < vc.index("="):
            option_id = vc[vc.index(" ") + 1:].split("=", 1)[0].strip()
            if option_id:
                ids.add(option_id)
    return ids


def snapshot_option_names(snapshot: Any, context: Any = None) -> dict[str, str]:
    """``{option_id: PDM option name}`` for every option a snapshot's surcharge
    records reference.

    Names come from the loaded snapshot first; ids it does not carry are read
    from PDM (``fetch_option_names``) when a PDM connection is available and the
    snapshot is not an imported MDB. A failed lookup is remembered on the
    snapshot and falls back to ``Surcharge <id>``; it never raises.
    """
    names = option_name_map(getattr(snapshot, "options", []) or [])
    # PDM options matched to MDB properties are not held as options: keep their names.
    state = getattr(snapshot, "workflow_state", None)
    link = state.get("pdm_link") if isinstance(state, dict) else None
    for option_id, name in ((link or {}).get("option_names") or {}).items():
        names.setdefault(str(option_id), str(name))
    wanted = surcharge_option_ids(getattr(snapshot, "price_records", []) or [])
    missing = {i for i in wanted if not names.get(i)}
    if not missing:
        return names
    cache = getattr(snapshot, "_surcharge_option_names", None)
    if cache is None:
        cache = {}
        try:
            snapshot._surcharge_option_names = cache
        except Exception:  # pragma: no cover - frozen/slotted snapshot
            pass
    unknown = {i for i in missing if i not in cache}
    source = str(getattr(getattr(snapshot, "metadata", None), "source", "") or "").upper()
    repository = getattr(getattr(context, "pdm_service", None), "repository", None)
    fetch = getattr(repository, "fetch_option_names", None)
    if unknown and callable(fetch) and source != "MDB":
        try:
            for row in fetch(sorted(unknown)):
                cache[str(row.OptionId)] = str(row.Name or "")
        except Exception:
            pass
        for i in unknown:
            cache.setdefault(i, "")   # remember misses: no repeated lookups
    for i in missing:
        if cache.get(i):
            names[i] = cache[i]
    return names


def legacy_surcharge_text(option_id: Any) -> str:
    """The id-only text PDM / earlier builds wrote: ``Surcharge <option id>``."""
    return f"Surcharge {str(option_id).strip()}"


def price_text_labels(variant_condition: str, product_code: str = "",
                      option_names: dict[str, str] | None = None) -> tuple[str, str]:
    """``(com_TextName, display text)`` PDM derives for a global variant condition.

    * ``"ITEM 8=1FD"`` (space before ``=``): a surcharge row. Name ``8`` (the
      option id, shared by every value of the option); display ``Surcharge 8``,
      or ``Surcharge <option name>`` when ``option_names`` resolves the id.
    * any other condition without ``_``: name = the condition, display
      ``"<condition>  (<Product_Code>)"``.
    * a condition containing ``_``: name = display = the condition.
    """
    vc = variant_condition or ""
    display = vc
    if " " in vc and "=" in vc and vc.index(" ") < vc.index("="):
        option_id = vc[vc.index(" ") + 1:].split("=", 1)[0]
        resolved = (option_names or {}).get(option_id.strip(), "")
        display = surcharge_label(resolved, option_id)
        return option_id, display
    elif "_" not in vc:
        display = f"{vc}  ({product_code})" if product_code else vc
    name = display.replace("Surcharge ", "")
    if "  (" in name:
        name = name[:name.index("  (")]
    return name, display


def surcharge_label(option_name: Any, option_id: Any = "") -> str:
    """Display text of a surcharge price line, resolved from the PDM option name.

    ``Worktop finish`` (option 6027) -> ``Surcharge worktop finish``; ``Finish``
    (6031) -> ``Surcharge finish``. Nothing is hardcoded per option: only the
    first letter of the PDM name is lower-cased (an all-caps acronym such as
    ``LED`` is kept). With no PDM name the label falls back to PDM's own
    ``Surcharge <option id>`` text, and with neither it is empty, so a missing
    option never yields a misleading description.
    """
    name = " ".join(str(option_name or "").split())
    if name:
        if not name[:2].isupper():
            name = name[0].lower() + name[1:]
        return f"Surcharge {name}"
    oid = str(option_id or "").strip()
    return f"Surcharge {oid}" if oid else ""


def text_column_prefix(columns: Iterable[str]) -> str:
    """PDM's ``GetPConTextColumnNamePrefixForWorkspace``: the first ``com_Text_*``
    column's name up to and including its last underscore (``com_Text_1_``)."""
    for name in columns:
        if name.startswith("com_Text_"):
            return name[:name.rindex("_") + 1]
    return ""


def language_columns(columns: Iterable[str]) -> list[str]:
    """The ``<prefix>en/de/fr/nl/it`` columns that exist in ``tCOMd_Text``."""
    cols = list(columns)
    prefix = text_column_prefix(cols)
    if not prefix:
        return []
    present = set(cols)
    return [prefix + lang for lang in LANGUAGES if prefix + lang in present]


def name_key(name: Any) -> str:
    """Text names compare case-insensitively, as Jet's ``=`` does in PDM's lookup."""
    return str(name or "").strip().casefold()


# Status of a price row's text block as the UI shows it.
STATUS_EXISTING = "existing"      # id read from the MDB (reused / preserved / imported)
STATUS_CREATED = "created"        # written by an export and read back
STATUS_NEW = "new"                # proposed: will be created, NOT written yet
STATUS_MISSING = "missing"        # a global row with no text reference
STATUS_BLOCKED = "blocked"        # missing/ambiguous mapping: row would not be inserted
STATUS_UNVERIFIED = "unverified"  # written but the read-back did not confirm it
STATUS_UNCHECKED = "unchecked"    # computed price not compared with an MDB yet
STATUS_NA = "n/a"                 # article prices carry no text block

ISSUE_STATUSES = (STATUS_MISSING, STATUS_BLOCKED, STATUS_UNVERIFIED)


def row_result_key(entry: dict) -> tuple:
    """``PriceRecord.key()`` of the record a row-level text result belongs to."""
    return (entry.get("table") == "tCOMd_GlobalPrice", entry.get("article_code", ""),
            entry.get("computed_variant_condition", entry.get("variant_condition", "")), entry.get("level", ""),
            str(entry.get("currency", "")).upper())


def record_result_key(record) -> tuple:
    return (record.is_global, record.article_code, record.variant_condition,
            record.level, (record.currency or "").upper())


def surcharge_option_id(variant_condition: str) -> str:
    """Option id of an article/global surcharge condition (``"AF 8=21"`` -> ``"8"``);
    empty for a base condition. Same parse as :func:`price_text_labels`."""
    vc = variant_condition or ""
    if " " in vc and "=" in vc and vc.index(" ") < vc.index("="):
        return vc[vc.index(" ") + 1:].split("=", 1)[0].strip()
    return ""


REASON_BASE_NO_TEXT = "base price rows carry no text block"


def resolve_article_text_blocks(records, baseline, price_texts: dict[str, str] | None = None,
                                names_by_id: dict[str, str] | None = None) -> dict:
    """Link computed ARTICLE upcharge records to the MDB's ``price`` text blocks.

    Rule (``OcdExportService`` price rows + every real OCD MDB checked): a level-``X``
    ``tCOMd_Price`` row links to the ``price`` text whose name is the surcharge's OPTION
    id, shared by every value/variant of that option; level-``B`` rows carry none. An id
    is only ever one the MDB already holds, taken from ``baseline`` (imported rows):
    the identical row's own link wins (preserved, a differing option-wide id is a
    conflict); else the option's single shared id; several ids or none stay unresolved
    with a reason. Nothing is invented. Mutates ``text_id`` / ``text_content`` /
    ``text_reason`` on the records and returns diagnostics. Global records are skipped.

    ``names_by_id`` (``{text id: com_TextName}`` of the MDB's price texts, when known) lets
    the rule be checked, not assumed: only a text NAMED like the option counts. Legacy MDBs
    hold a few rows linked to another option's text; those are reported as conflicts and the
    option's own text is used. Without the map the option's imported ids are used as they are.
    """
    price_texts = price_texts or {}
    by_key: dict[tuple, set[str]] = {}
    by_option: dict[str, set[str]] = {}
    for rec in baseline or []:
        tid = str(getattr(rec, "text_id", "") or "")
        if rec.is_global or not tid:
            continue
        by_key.setdefault(
            (rec.article_code, rec.variant_condition, rec.level, (rec.currency or "").upper()), set()
        ).add(tid)
        oid = surcharge_option_id(rec.variant_condition)
        if oid and (rec.level or "").upper() == "X":
            by_option.setdefault(oid, set()).add(tid)
    out = {"records_processed": 0, "with_text": 0, "without_text": 0,
           "unresolved": 0, "conflicts": 0, "reasons": {}, "conflict_details": [],
           "mislinked_baseline_rows": 0, "mislinked_details": []}
    if names_by_id:
        # Audit of the MDB itself, independent of record keys (several price lists can share
        # one currency, so a bad row in one list is invisible to a per-key check).
        for rec in baseline or []:
            tid = str(getattr(rec, "text_id", "") or "")
            oid = surcharge_option_id(rec.variant_condition)
            if (rec.is_global or not tid or not oid or (rec.level or "").upper() != "X"):
                continue
            if name_key(names_by_id.get(tid, "")) != name_key(oid):
                out["mislinked_baseline_rows"] += 1
                if len(out["mislinked_details"]) < 20:
                    out["mislinked_details"].append(
                        f"{rec.article_code} {rec.variant_condition} [{rec.currency}] links text {tid} "
                        f"('{names_by_id.get(tid, '?')}'), expected option {oid}'s text")

    def reason(rec, text, unresolved=True):
        rec.text_id, rec.text_content, rec.text_reason = "", "", text
        out["without_text"] += 1
        out["unresolved"] += int(unresolved)
        out["reasons"][text] = out["reasons"].get(text, 0) + 1

    for rec in records:
        if rec.is_global:
            continue
        out["records_processed"] += 1
        oid = surcharge_option_id(rec.variant_condition)
        if (rec.level or "B").upper() != "X" or not oid:
            reason(rec, REASON_BASE_NO_TEXT, unresolved=False)
            continue
        key = (rec.article_code, rec.variant_condition, rec.level, (rec.currency or "").upper())
        shared = by_option.get(oid, set())
        if names_by_id:
            correct = {t for t in shared if name_key(names_by_id.get(t, "")) == name_key(oid)}
        else:
            correct = shared
        ids_here = by_key.get(key, set())
        # Prefer a link whose text is named like the option; without the name map only an
        # unambiguous single link is an "own" link.
        good_here = ids_here & correct if names_by_id else set()
        own = (sorted(good_here)[0] if good_here
               else (sorted(ids_here)[0] if (ids_here and (names_by_id or len(ids_here) == 1)) else None))
        if own and (not names_by_id or own in correct):
            chosen = own
            if correct - {own}:
                out["conflicts"] += 1
                out["conflict_details"].append(
                    f"{rec.article_code}{rec.variant_condition}: MDB row links text {own}, "
                    f"option {oid} elsewhere links {sorted(correct - {own})}; MDB link kept")
        elif len(correct) == 1:
            chosen = next(iter(correct))
            if own:
                out["conflicts"] += 1
                out["conflict_details"].append(
                    f"{rec.article_code}{rec.variant_condition}: MDB row links text {own} "
                    f"('{names_by_id.get(own, '?')}'), not option {oid}'s text; using {chosen}")
        elif len(correct) > 1:
            out["conflicts"] += 1
            out["conflict_details"].append(
                f"option {oid}: {len(correct)} different text blocks in the MDB {sorted(correct)}")
            reason(rec, f"option {oid} links to {len(correct)} different price texts in the MDB (ambiguous)")
            continue
        else:
            reason(rec, f"no price text for option {oid} among the MDB's imported rows "
                        "(an export would have to create it)")
            continue
        rec.text_id = chosen
        rec.text_content = price_texts.get(name_key(oid), "")
        rec.text_reason = ""
        out["with_text"] += 1
    return out


def text_block_cells(record, result: dict | None = None, from_mdb: bool = False,
                     price_texts: dict[str, str] | None = None) -> tuple[str, str, str]:
    """``(Text Block ID, Text Block, status)`` of one price row.

    An id is only ever one that exists in the MDB: a text that an export would
    create is shown as "New (not written)" until a verified export wrote it.
    ``price_texts`` maps text name -> English content for imported MDBs.
    """
    if not record.is_global:
        text_id = getattr(record, "text_id", "")
        if text_id:
            name = surcharge_option_id(record.variant_condition)
            return str(text_id), _describe(name, getattr(record, "text_content", "")), STATUS_EXISTING
        if getattr(record, "text_reason", "") and (record.level or "").upper() == "X":
            return "Unresolved", record.text_reason, STATUS_MISSING
        return "\u2014", "", STATUS_NA
    name, display = price_text_labels(record.variant_condition, getattr(record, "product_code", ""))
    if result is not None:
        action, text_id = result.get("action"), result.get("text_id")
        label = result.get("text_content") or result.get("text_name") or name
        if action in (ACTION_REUSE, ACTION_PRESERVE):
            return str(text_id), _describe(result.get("text_name") or name, result.get("text_content")), STATUS_EXISTING
        if action in (ACTION_CREATE, ACTION_LINK_NEW):
            text_name = result.get("text_name") or name
            if text_id is not None and result.get("text_status") == STATUS_CREATED:
                return str(text_id), _describe(text_name, label), STATUS_CREATED
            if result.get("text_status") == STATUS_UNVERIFIED:
                return "Unverified", _describe(text_name, label), STATUS_UNVERIFIED
            return "New (not written)", _describe(text_name, result.get("text_content") or display), STATUS_NEW
        if action == ACTION_UNLINKED:
            return "Missing", "no text reference on the existing row", STATUS_MISSING
        if action == ACTION_SKIP:
            return "Blocked", result.get("reason") or "text mapping missing or ambiguous", STATUS_BLOCKED
    if from_mdb:
        if getattr(record, "text_id", ""):
            content = (price_texts or {}).get(name_key(name), "")
            return str(record.text_id), _describe(name, content), STATUS_EXISTING
        return "Missing", "no text reference", STATUS_MISSING
    return "Not checked", f"{name} (proposed)", STATUS_UNCHECKED


def _describe(name: str, content: str | None) -> str:
    content = (content or "").strip()
    return f"{name} \u2014 {content}" if content and content != name else name
