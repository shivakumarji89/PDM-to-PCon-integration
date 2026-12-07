"""Compare parsed Excel features against PDM properties. Pure and read-only.

Descriptions and codes are compared independently: a matching description never implies a
matching code. Descriptions compare case- and whitespace-insensitively; codes compare exactly
(after trimming), since order codes are case-significant.
"""
from __future__ import annotations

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
) -> list[CompareRow]:
    rows: list[CompareRow] = []
    used: set[str] = set()
    for feature in sheet.features:
        label = feature.name or feature.description
        xl_desc = feature.description or feature.name
        forced_property = (property_mappings or {}).get(str(feature.row))
        prop = next((p for p in pdm if p.id == str(forced_property)), None) if forced_property else None
        ambiguous = False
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
        rows.append(CompareRow("property", label, prop.name, prop.code, xl_desc, feature.code,
                               _prop_status(feature, prop), prop.id, "", prop.is_option, feature.row))
        rows.extend(_compare_values(feature, prop, label, value_mappings or {}))
    if list_pdm_only:
        for prop in pdm:
            if prop.id not in used:
                rows.append(CompareRow("property", prop.name, prop.name, prop.code, "", "",
                                       PDM_ONLY_PROPERTY, prop.id, "", prop.is_option))
    return rows


def _compare_values(
    feature: ExcelFeature, prop: PdmProperty, label: str,
    value_mappings: dict[str, str] | None = None,
) -> list[CompareRow]:
    out: list[CompareRow] = []
    pdm_vals = list(prop.values)
    taken: set[str] = set()

    def row(status, v=None, pv=None):
        out.append(CompareRow(
            "value", label,
            (pv.value or "") if pv else "", (pv.code or "") if pv else "",
            v.description if v else "", v.code if v else "", status,
            prop.id, str(pv.id) if pv is not None else "", prop.is_option, v.row if v else 0))

    for v in feature.values:
        d, c = norm(v.description), v.code.strip()
        forced_id = (value_mappings or {}).get(f"{feature.row}:{v.row}")
        if forced_id == "__new__":
            row(EXCEL_ONLY_VALUE, v)
            continue
        if forced_id:
            forced = next((p for p in pdm_vals if str(p.id) == str(forced_id)), None)
            if forced is not None and str(forced.id) not in taken:
                taken.add(str(forced.id))
                status = MATCH if d == norm(forced.value) and (not c or c == (forced.code or "").strip()) else (
                    DESC_DIFF if d != norm(forced.value) else CODE_DIFF)
                row(status, v, forced)
                continue
        by_desc = [p for p in pdm_vals if d and norm(p.value) == d and str(p.id) not in taken]
        by_code = [p for p in pdm_vals if c and (p.code or "").strip() == c and str(p.id) not in taken]
        if len(by_desc) > 1 or (by_desc and by_code and by_desc[0] is not by_code[0]):
            row(AMBIGUOUS, v)
            continue
        if by_desc:
            pv = by_desc[0]
            taken.add(str(pv.id))
            if not c:
                row(CODE_BLANK, v, pv)
            elif c == (pv.code or "").strip():
                row(MATCH, v, pv)
            else:
                row(CODE_DIFF, v, pv)
        elif len(by_code) == 1:
            pv = by_code[0]
            taken.add(str(pv.id))
            row(DESC_DIFF if d else CODE_BLANK, v, pv)
        elif len(by_code) > 1:
            row(AMBIGUOUS, v)
        else:
            row(EXCEL_ONLY_VALUE, v)
    for pv in pdm_vals:
        if str(pv.id) not in taken:
            row(PDM_ONLY_VALUE, None, pv)
    return out


def needs_review(rows: list[CompareRow], sheet: ParsedSheet) -> bool:
    """Ambiguous mappings or Excel properties with no PDM counterpart need a human decision."""
    return any(r.status in (AMBIGUOUS, EXCEL_ONLY_PROPERTY) for r in rows) or bool(sheet.issues)


def summarize(rows: list[CompareRow]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    return counts
