"""Wide-layout parsing for the Product Owner sheet.

Layout: ``Product Prefix | Version | Product Description | Product | <feature columns...> | Notes``.

* ``Product Prefix`` starts a block; following rows with a blank prefix continue it, which is how a
  feature gets several values.
* ``Version`` / ``Product Description`` / ``Product`` are identification metadata, not features.
  ``Product`` is also parsed as a *candidate* (``sheet.meta_features``) because it carries a
  description/code pair; ``scope.py`` promotes it to an Attribute only when PDM has one by that name.
* ``Notes`` is kept separately (``sheet.notes``), never attached to a feature.
* A feature header cell owns the blank header cells to its right (merged cells copy as blank), so a
  feature group is 1 column (descriptions only) or 2 adjacent columns (description + code).
  An optional row directly under the header labelling the columns "Description" / "Code" is
  authoritative, in either order. Without labels the order is description then code; that is
  disclosed in ``sheet.assumptions``, and content that contradicts it is reported and the feature
  skipped rather than guessed.
* Every non-metadata column is parsed here; deciding which are Attributes (vs Options / finishes)
  is ``scope.py``'s job, because it needs PDM.
* Blank cells stay blank; they never mean "delete".
"""
from __future__ import annotations

import re

from models.import_compare import ExcelFeature, ExcelValue, ParsedSheet
from services.import_compare.parser import _norm_header, norm

META_HEADERS = {"version", "product description", "product"}
PRODUCT_CANDIDATE = "product"
SUBLABELS = {"description", "desc", "code", "value", "name", "value description", "value code",
             "order code", "option", "option code"}
MAX_GROUP_WIDTH = 2


def _code_like(text: str) -> bool:
    return bool(text) and len(text) <= 6 and not re.search(r"\s", text)


def feature_groups(header: list[str], cols: dict[str, int]):
    """-> ([(name, first_col, last_col)] features, [(name, first_col, last_col)] metadata)."""
    reserved = {i for i in (cols.get("prefix"), cols.get("notes")) if i is not None}
    groups: list = []          # entries are [name, first, last, is_meta] or None
    for i, cell in enumerate(header):
        h = cell.strip()
        if i in reserved:
            groups.append(None)          # reserved columns end the previous group
        elif h:
            groups.append([h, i, i, _norm_header(h) in META_HEADERS])
        elif groups and groups[-1] is not None:
            groups[-1][2] = i
        else:
            groups.append(None)
    live = [g for g in groups if g is not None]
    return ([(g[0], g[1], g[2]) for g in live if not g[3]],
            [(g[0], g[1], g[2]) for g in live if g[3]])


def parse_wide(sheet: ParsedSheet, hrow: int, cols: dict[str, int]) -> ParsedSheet:
    grid = sheet.grid
    groups, meta_groups = feature_groups(grid[hrow], cols)
    first_data = hrow + 1
    labels: dict[int, str] = {}
    if first_data < len(grid):
        sub = grid[first_data]
        cells = {i: _norm_header(c) for i, c in enumerate(sub) if c.strip()}
        prefix_cell = sub[cols["prefix"]].strip() if cols["prefix"] < len(sub) else ""
        if cells and not prefix_cell and all(v in SUBLABELS for v in cells.values()):
            labels = {i: ("code" if "code" in v else "desc") for i, v in cells.items()}
            first_data += 1

    def cell(row, i):
        return row[i].strip() if i is not None and i < len(row) else ""

    data: list[tuple[int, list[str]]] = []
    prefix = ""
    for r in range(first_data, len(grid)):
        row = grid[r]
        if not any(c.strip() for c in row):
            continue
        p = cell(row, cols["prefix"])
        if p:
            prefix = p
            if p not in sheet.prefixes:
                sheet.prefixes.append(p)
        elif not prefix:
            sheet.issues.append(f"Row {r + 1}: data before any Product Prefix - skipped.")
            continue
        data.append((r, row))
    if not data:
        sheet.issues.append("No data rows found below the header.")
        return sheet

    if cols.get("notes") is not None:
        sheet.notes = [(r + 1, cell(row, cols["notes"])) for r, row in data if cell(row, cols["notes"])]

    def read_group(name: str, first: int, last: int) -> ExcelFeature | None:
        span = list(range(first, last + 1))

        # Merged feature headers can span many clipboard columns even when the
        # feature itself occupies only a description/code pair. Use the explicit
        # subheader row when present; otherwise inspect which columns actually
        # contain data. Empty columns inside the merged range are layout padding,
        # not part of the feature.
        labelled = [c for c in span if labels.get(c) in ("desc", "code")]
        occupied = [
            c for c in span
            if any(cell(row, c) for _r, row in data)
        ]
        if labelled:
            if len(labelled) > MAX_GROUP_WIDTH:
                sheet.issues.append(
                    f"Column '{name}': {len(labelled)} Description/Code-labelled columns found; "
                    "only one description column and one code column are supported - skipped.")
                return None
            # A partially labelled pair is not enough to discard the other
            # populated column; use the data footprint to complete that pair.
            value_cols = (occupied if len(labelled) == 1 and len(occupied) == 2
                          else labelled)
        elif len(occupied) <= MAX_GROUP_WIDTH:
            # Preserve a truly empty, ordinary 1- or 2-column feature so its
            # property can still be represented in the comparison.
            value_cols = occupied or span[:min(len(span), MAX_GROUP_WIDTH)]
        else:
            sheet.issues.append(
                f"Column '{name}' spans {len(span)} columns and has data in "
                f"{len(occupied)} columns (cols {first + 1}-{last + 1}); cannot identify one "
                "description/code pair safely - skipped.")
            return None

        if len(value_cols) > MAX_GROUP_WIDTH:
            sheet.issues.append(f"Column '{name}': unsupported feature width - skipped.")
            return None
        desc_col, code_col = value_cols[0], (value_cols[1] if len(value_cols) == 2 else None)
        if len(value_cols) == 2:
            roles = [labels.get(c) for c in value_cols]
            if roles in (["code", "desc"], ["code", None], [None, "code"]):
                desc_col, code_col = value_cols[1], value_cols[0]
            elif roles in (["desc", "code"], ["desc", None], [None, "desc"]):
                desc_col, code_col = value_cols[0], value_cols[1]
            elif roles[0] == roles[1] and roles[0] is not None:
                sheet.issues.append(f"Column '{name}': both columns are labelled '{roles[0]}' - skipped.")
                return None
            else:
                firsts = [cell(row, value_cols[0]) for _r, row in data if cell(row, value_cols[0])]
                seconds = [cell(row, value_cols[1]) for _r, row in data if cell(row, value_cols[1])]
                if firsts and all(_code_like(v) for v in firsts) and any(not _code_like(v) for v in seconds):
                    sheet.issues.append(
                        f"Column '{name}': ambiguous - column {value_cols[0] + 1} looks like codes and column "
                        f"{value_cols[1] + 1} like descriptions, but there are no Description/Code labels. "
                        "Add a label row under the header - skipped.")
                    return None
                sheet.assumptions.append(
                    f"'{name}': no Description/Code labels; read columns "
                    f"{desc_col + 1}/{code_col + 1} as description then code.")
        feature = ExcelFeature(name=name, row=hrow + 1, col=first)
        seen: set[tuple[str, str]] = set()
        for r, row in data:
            d = cell(row, desc_col)
            c = cell(row, code_col) if code_col is not None else ""
            if not (d or c) or (norm(d), c) in seen:   # blank, or repeated down the block
                continue
            seen.add((norm(d), c))
            feature.values.append(ExcelValue(d, c, "", r + 1))
        return feature

    for name, first, last in meta_groups:
        feature = read_group(name, first, last)
        if feature is None:
            continue
        sheet.meta[name] = next((v.description for v in feature.values if v.description), "")
        if _norm_header(name) == PRODUCT_CANDIDATE:
            sheet.meta_features.append(feature)

    for name, first, last in groups:
        feature = read_group(name, first, last)
        if feature is None:
            continue
        merged = next((f for f in sheet.features if norm(f.name) == norm(name)), None)
        if merged is not None:
            known = {(norm(v.description), v.code) for v in merged.values}
            merged.values += [v for v in feature.values if (norm(v.description), v.code) not in known]
            sheet.issues.append(f"Feature '{name}' appears in more than one column - values combined.")
        else:
            sheet.features.append(feature)
    if not sheet.features:
        sheet.issues.append("No usable feature columns found.")
    return sheet
