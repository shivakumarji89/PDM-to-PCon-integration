"""Parse a range copied from Excel (tab-separated clipboard text). Pure, no Qt/snapshot."""
from __future__ import annotations

import csv
import io
import re

from models.import_compare import ExcelFeature, ExcelValue, ParsedSheet

_ROLE_HEADERS = {
    "prefix": {"product prefix", "prefix", "base article", "base article id", "base", "article",
               "article prefix", "product"},
    "feature": {"feature", "feature name", "property", "property name", "attribute",
                "attribute name", "feature title"},
    "feature_desc": {"feature description", "property description", "attribute description"},
    "feature_code": {"feature code", "property code", "attribute code"},
    "value": {"value", "value description", "value name", "feature value", "option",
              "option description", "values"},
    "value_code": {"value code", "code", "option code", "order code", "letter", "value id"},
    "notes": {"note", "notes", "comment", "comments", "remark", "remarks"},
}


def norm(text: str) -> str:
    """Comparison form: casefolded, whitespace collapsed."""
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _norm_header(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold()).strip()


def read_grid(text: str) -> list[list[str]]:
    """Excel clipboard text -> rectangular grid. Empty cells and column positions are kept."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    rows = [list(r) for r in csv.reader(io.StringIO(text), delimiter="\t", quotechar='"')]
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    width = max((len(r) for r in rows), default=0)
    return [r + [""] * (width - len(r)) for r in rows]


def _map_headers(row: list[str]) -> dict[str, int]:
    cols: dict[str, int] = {}
    for idx, cell in enumerate(row):
        h = _norm_header(cell)
        if h == "description":          # bare "Description": the value's, unless taken
            cols.setdefault("value" if "value" not in cols else "feature_desc", idx)
            continue
        for role, names in _ROLE_HEADERS.items():
            if h in names and role not in cols:
                cols[role] = idx
                break
    return cols


_MIN_WIDE_FEATURES = 3


def parse_sheet(text: str) -> ParsedSheet:
    """Parse pasted Excel cells into features/values. Never raises on bad input; reports issues."""
    sheet = ParsedSheet(grid=read_grid(text))
    if not sheet.grid:
        sheet.issues.append("Nothing pasted.")
        return sheet
    for i, row in enumerate(sheet.grid[:10]):
        cols = _map_headers(row)
        mapped = set(cols.values())
        unknown = [c for j, c in enumerate(row) if c.strip() and j not in mapped]
        long_ok = ("feature" in cols or "value" in cols) and len(cols) >= 2
        wide_ok = "prefix" in cols and len(unknown) >= _MIN_WIDE_FEATURES
        if long_ok and wide_ok:
            sheet.header_row = i
            sheet.issues.append(
                f"Row {i + 1}: ambiguous layout - the header has long-layout columns "
                f"({', '.join(r for r in cols if r != 'prefix')}) and {len(unknown)} other columns. "
                "Rename the feature columns or remove the extra columns.")
            return sheet
        if wide_ok:
            from services.import_compare.wide_parser import parse_wide
            sheet.header_row, sheet.columns, sheet.layout = i, cols, "wide"
            return parse_wide(sheet, i, cols)
        if long_ok:
            sheet.header_row, sheet.columns, sheet.layout = i, cols, "long"
            break
    if sheet.header_row < 0:
        sheet.issues.append(
            "Header row not recognised. Use the long layout (Product Prefix, Feature, Feature "
            "Description, Feature Code, Value, Value Code, Notes) or the wide layout (Product Prefix "
            "followed by one column per feature, Notes last)."
        )
        return sheet
    cols = sheet.columns
    if "feature" not in cols and "feature_desc" not in cols:
        sheet.issues.append("No Feature / Property column found.")
        return sheet

    def cell(row, role):
        i = cols.get(role)
        return row[i].strip() if i is not None and i < len(row) else ""

    current: ExcelFeature | None = None
    seen_prefix: list[str] = []
    for ridx in range(sheet.header_row + 1, len(sheet.grid)):
        row = sheet.grid[ridx]
        if not any(c.strip() for c in row):
            continue
        rownum = ridx + 1
        prefix = cell(row, "prefix")
        if prefix and prefix not in seen_prefix:
            seen_prefix.append(prefix)
        name, fdesc, fcode = cell(row, "feature"), cell(row, "feature_desc"), cell(row, "feature_code")
        if name or fdesc or fcode:
            name = name or fdesc
            # A blank-prefix / repeated feature line continues the previous feature.
            if current is not None and norm(current.name) == norm(name):
                current.description = current.description or fdesc
                current.code = current.code or fcode
            else:
                current = ExcelFeature(name=name, description=fdesc, code=fcode, row=rownum,
                                       notes="" if "value" in cols else cell(row, "notes"))
                sheet.features.append(current)
        vals, vcodes = cell(row, "value"), cell(row, "value_code")
        if not (vals or vcodes):
            continue
        if current is None:
            sheet.issues.append(f"Row {rownum}: value without a feature above it - skipped.")
            continue
        vlist = [v.strip() for v in vals.split("\n")] if vals else [""]
        clist = [c.strip() for c in vcodes.split("\n")] if vcodes else [""]
        if len(vlist) > 1 or len(clist) > 1:
            if len(vlist) != len(clist) and len(vlist) > 1 and len(clist) > 1:
                sheet.issues.append(
                    f"Row {rownum}: {len(vlist)} value lines vs {len(clist)} code lines - paired by position.")
            n = max(len(vlist), len(clist))
            vlist += [""] * (n - len(vlist))
            clist += [""] * (n - len(clist))
        for v, c in zip(vlist, clist):
            if v or c:
                current.values.append(ExcelValue(v, c, cell(row, "notes"), rownum))
    sheet.prefixes = seen_prefix
    if not sheet.features:
        sheet.issues.append("No feature rows found below the header.")
    return sheet
