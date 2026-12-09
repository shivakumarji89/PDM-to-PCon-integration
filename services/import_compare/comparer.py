"""Compare parsed Excel features against PDM properties. Pure and read-only.

Descriptions and codes are compared independently: a matching description never implies a
matching code. Descriptions compare case- and whitespace-insensitively; codes compare exactly
(after trimming), since order codes are case-significant.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from models.import_compare import (
    AMBIGUOUS, CODE_BLANK, CODE_DIFF, DESC_DIFF, EXCEL_ONLY_PROPERTY, EXCEL_ONLY_VALUE, MATCH,
    PDM_ONLY_PROPERTY, PDM_ONLY_VALUE, CompareRow, ExcelFeature, ParsedSheet,
)
from services.import_compare.matcher import PdmProperty
from services.import_compare.parser import norm


def _pair_property(feature: ExcelFeature, pdm: list[PdmProperty], used: set[str]):
    """-> (PdmProperty | None, ambiguous: bool)."""
    for key in (feature.name, feature.description):
        k = norm(key)
        if not k:
            continue
        hits = [p for p in pdm if norm(p.name) == k and p.id not in used]
        if len(hits) == 1:
            return hits[0], False
        if len(hits) > 1:
            return None, True
    code = feature.code.strip()
    if code:
        hits = [p for p in pdm if p.code.strip() == code and p.id not in used]
        if len(hits) == 1:
            return hits[0], False
        if len(hits) > 1:
            return None, True
    return None, False


def _value_name_key(value: str) -> str:
    """Normalise value labels while ignoring harmless spacing and punctuation differences."""
    return re.sub(r"[^a-z0-9]+", "", norm(value))


def _unique_near_name_match(description: str, candidates: list) -> object | None:
    """Return one very close, unambiguous value-name match (e.g. a one-letter transposition).

    This is deliberately conservative. Similarity is used only when there is one clear best
    candidate; otherwise the row remains unmatched for manual review.
    """
    source = _value_name_key(description)
    if not source:
        return None
    scored = sorted(
        ((SequenceMatcher(None, source, _value_name_key(v.value)).ratio(), v)
         for v in candidates if _value_name_key(v.value)),
        key=lambda item: item[0], reverse=True,
    )
    if not scored or scored[0][0] < 0.92:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05:
        return None
    return scored[0][1]


def _prop_status(feature: ExcelFeature, prop: PdmProperty) -> str:
    xl_desc = feature.description or feature.name
    if norm(xl_desc) != norm(prop.name) and norm(feature.name) != norm(prop.name):
        return DESC_DIFF
    if feature.code.strip() and feature.code.strip() != prop.code.strip():
        return CODE_DIFF
    return MATCH


def compare_sheet(
    sheet: ParsedSheet, pdm: list[PdmProperty], list_pdm_only: bool = True,
    property_mappings: dict[str, str] | None = None,
    value_mappings: dict[str, str] | None = None,
    class_property_names: dict[str, str] | None = None,
    class_values: dict[tuple[str, str], tuple[str, str]] | None = None,
) -> list[CompareRow]:
    rows: list[CompareRow] = []
    used: set[str] = set()
    for feature in sheet.features:
        label = feature.name or feature.description
        xl_desc = feature.description or feature.name
        forced_property = (property_mappings or {}).get(str(feature.row))
        prop = next((p for p in pdm if p.id == str(forced_property)), None) if forced_property else None
        ambiguous = False
        # A PDM property can be assigned to only one Excel property in this comparison.
        # Reject stale/duplicate saved assignments instead of silently reusing the same PDM property.
        if prop is not None and prop.id in used:
            prop = None
            ambiguous = True
        if prop is None and not forced_property:
            prop, ambiguous = _pair_property(feature, pdm, used)
        if ambiguous:
            rows.append(CompareRow("property", label, "", "", xl_desc, feature.code, AMBIGUOUS,
                                   xl_row=feature.row))
            for v in feature.values:
                rows.append(CompareRow("value", label, "", "", v.description, v.code, AMBIGUOUS,
                                       xl_row=v.row))
            continue
        if prop is None:
            rows.append(CompareRow("property", label, "", "", xl_desc, feature.code,
                                   EXCEL_ONLY_PROPERTY, xl_row=feature.row))
            for v in feature.values:
                rows.append(CompareRow("value", label, "", "", v.description, v.code,
                                       EXCEL_ONLY_VALUE, xl_row=v.row))
            continue
        used.add(prop.id)
        class_name = (class_property_names or {}).get(str(prop.id), "")
        property_status = (
            _prop_status(feature, prop) if class_property_names is None
            else (DESC_DIFF if class_name and norm(xl_desc) != norm(class_name) else MATCH)
        )
        rows.append(CompareRow("property", label, prop.name, prop.code, xl_desc, feature.code,
                               property_status, prop.id, "", prop.is_option, feature.row,
                               class_name, ""))
        rows.extend(_compare_values(
            feature, prop, label, value_mappings or {}, class_values
        ))
    if list_pdm_only:
        for prop in pdm:
            if prop.id not in used:
                class_name = (class_property_names or {}).get(str(prop.id), "")
                rows.append(CompareRow("property", prop.name, prop.name, prop.code, "", "",
                                       PDM_ONLY_PROPERTY, prop.id, "", prop.is_option,
                                       0, class_name, ""))
    return rows


def _compare_values(
    feature: ExcelFeature, prop: PdmProperty, label: str,
    value_mappings: dict[str, str] | None = None,
    class_values: dict[tuple[str, str], tuple[str, str]] | None = None,
) -> list[CompareRow]:
    out: list[CompareRow] = []
    pdm_vals = list(prop.values)
    taken: set[str] = set()

    shown_details: set[tuple[str, str]] = set()

    def row(status, v=None, pv=None, class_detail=None):
        class_desc, class_code = class_detail or ("", "")
        if class_detail is not None:
            shown_details.add((class_desc, class_code))
        out.append(CompareRow(
            "value", label,
            (pv.value or "") if pv else "", (pv.code or "") if pv else "",
            v.description if v else "", v.code if v else "", status,
            prop.id, str(pv.id) if pv is not None else "", prop.is_option, v.row if v else 0,
            class_desc, class_code))

    for v in feature.values:
        d, c = norm(v.description), v.code.strip()
        forced_id = (value_mappings or {}).get(f"{feature.row}:{v.row}")
        if forced_id in ("__new__", "__skip__"):
            row(EXCEL_ONLY_VALUE, v)
            continue
        if forced_id:
            forced = next((p for p in pdm_vals if str(p.id) == str(forced_id)), None)
            if forced is not None and str(forced.id) not in taken:
                taken.add(str(forced.id))
                if class_values is None:
                    status = MATCH if d == norm(forced.value) and (not c or c == (forced.code or "").strip()) else (
                        DESC_DIFF if d != norm(forced.value) else CODE_DIFF)
                    row(status, v, forced)
                else:
                    class_detail = class_values.get((str(prop.id), str(forced.id)))
                    if class_detail is None:
                        row(EXCEL_ONLY_VALUE, v, forced)
                    else:
                        class_desc, class_code = class_detail
                        status = MATCH if d == norm(class_desc) and (not c or c == class_code.strip()) else (
                            DESC_DIFF if d != norm(class_desc) else CODE_DIFF)
                        row(status, v, forced, class_detail)
                continue
        available = [p for p in pdm_vals if str(p.id) not in taken]
        value_key = _value_name_key(v.description)
        by_desc = [p for p in available if value_key and _value_name_key(p.value) == value_key]
        by_code = [p for p in available if c and (p.code or "").strip() == c]
        if len(by_desc) > 1:
            row(AMBIGUOUS, v)
            continue
        if not by_desc:
            near = _unique_near_name_match(v.description, available)
            if near is not None:
                by_desc = [near]
        if by_desc:
            pv = by_desc[0]
            taken.add(str(pv.id))
            if class_values is None:
                if not c:
                    row(CODE_BLANK, v, pv)
                elif c == (pv.code or "").strip():
                    row(MATCH, v, pv)
                else:
                    row(CODE_DIFF, v, pv)
            else:
                class_detail = class_values.get((str(prop.id), str(pv.id)))
                if class_detail is None:
                    row(EXCEL_ONLY_VALUE, v, pv)
                else:
                    class_desc, class_code = class_detail
                    if not c:
                        row(CODE_BLANK if d == norm(class_desc) else DESC_DIFF, v, pv, class_detail)
                    elif d == norm(class_desc) and c == class_code.strip():
                        row(MATCH, v, pv, class_detail)
                    elif d != norm(class_desc):
                        row(DESC_DIFF, v, pv, class_detail)
                    else:
                        row(CODE_DIFF, v, pv, class_detail)
        elif len(by_code) == 1:
            pv = by_code[0]
            taken.add(str(pv.id))
            if class_values is None:
                row(DESC_DIFF if d else CODE_BLANK, v, pv)
            else:
                class_detail = class_values.get((str(prop.id), str(pv.id)))
                if class_detail is None:
                    row(EXCEL_ONLY_VALUE, v, pv)
                else:
                    class_desc, class_code = class_detail
                    row(DESC_DIFF if d != norm(class_desc) else (MATCH if not c or c == class_code.strip() else CODE_DIFF),
                        v, pv, class_detail)
        elif len(by_code) > 1:
            row(AMBIGUOUS, v)
        else:
            text_detail = (class_values or {}).get((str(prop.id), "__text__" + _value_name_key(v.description)))
            if class_values is not None and text_detail is not None:
                class_desc, class_code = text_detail
                status = MATCH if d == norm(class_desc) and (not c or c == class_code.strip()) else (
                    DESC_DIFF if d != norm(class_desc) else CODE_DIFF)
                row(status, v, None, text_detail)
            else:
                row(EXCEL_ONLY_VALUE, v)
    for pv in pdm_vals:
        if str(pv.id) not in taken:
            if class_values is None:
                row(PDM_ONLY_VALUE, None, pv)
            else:
                class_detail = class_values.get((str(prop.id), str(pv.id)))
                if class_detail is not None:
                    row(PDM_ONLY_VALUE, None, pv, class_detail)
    if class_values is not None:
        # Class Creation values with no PDM counterpart (manually created) still belong
        # in the comparison; they are keyed by text only.
        prefix = "__text__"
        for (pid, vkey), detail in class_values.items():
            if pid == str(prop.id) and vkey.startswith(prefix) and detail not in shown_details:
                shown_details.add(detail)
                row(PDM_ONLY_VALUE, None, None, detail)
    return out


def needs_review(rows: list[CompareRow], sheet: ParsedSheet) -> bool:
    """Ambiguous mappings or Excel properties with no PDM counterpart need a human decision."""
    return any(r.status in (AMBIGUOUS, EXCEL_ONLY_PROPERTY) for r in rows) or bool(sheet.issues)


def summarize(rows: list[CompareRow]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    return counts
