"""Storage helpers for independently pasted Import & Compare configuration sets.

A configuration set belongs to one Base Article and keeps its original clipboard
text/grid intact. Sets are deliberately not merged here; downstream derivation
must analyse each set independently before relation consolidation.
"""
from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from services.import_compare.parser import _norm_header, parse_sheet
from services.import_compare.wide_parser import META_HEADERS, SUBLABELS, feature_groups


def _sets(snapshot) -> list[dict]:
    if getattr(snapshot, "import_compare_configuration_sets", None) is None:
        snapshot.import_compare_configuration_sets = []
    return snapshot.import_compare_configuration_sets


def list_configuration_sets(snapshot, base_article: str | None = None) -> list[dict]:
    """Return stored sets, optionally restricted to one Base Article."""
    rows = _sets(snapshot)
    if base_article is None:
        return list(rows)
    wanted = str(base_article).strip().casefold()
    return [row for row in rows if str(row.get("base_article", "")).strip().casefold() == wanted]


def get_configuration_set(snapshot, set_id: str) -> dict | None:
    return next((row for row in _sets(snapshot) if row.get("id") == set_id), None)


def add_configuration_set(
    snapshot,
    base_article: str,
    name: str,
    excel_text: str,
    *,
    source_sheet: str = "",
) -> dict:
    """Store one independently analysed paste; duplicate names per base are rejected."""
    base = str(base_article or "").strip()
    label = str(name or "").strip()
    text = str(excel_text or "")
    if not base:
        raise ValueError("A Base Article is required.")
    if not label:
        raise ValueError("A configuration-set name is required.")
    if not text.strip():
        raise ValueError("Paste Excel configuration data before saving the set.")

    existing = list_configuration_sets(snapshot, base)
    if any(str(row.get("name", "")).strip().casefold() == label.casefold() for row in existing):
        raise ValueError(f'Configuration set "{label}" already exists for Base Article {base}.')

    parsed = parse_sheet(text)
    if not parsed.features:
        detail = " ".join(parsed.issues) or "No feature rows were recognised."
        raise ValueError(f"Cannot save this configuration set: {detail}")

    entry = {
        "id": uuid4().hex,
        "base_article": base,
        "name": label,
        "source_sheet": str(source_sheet or "").strip(),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "layout": parsed.layout,
        "header_row": parsed.header_row,
        "columns": dict(parsed.columns),
        "prefixes": list(parsed.prefixes),
        "grid": [list(row) for row in parsed.grid],
        "excel_text": text,
        "issues": list(parsed.issues),
        "analysis_status": "Not analysed",
        "dependencies": [],
        "review": [],
    }
    _sets(snapshot).append(entry)
    return entry


def remove_configuration_set(snapshot, set_id: str) -> bool:
    """Remove exactly one set by id. Returns False when it is not present."""
    rows = _sets(snapshot)
    for index, row in enumerate(rows):
        if row.get("id") == set_id:
            del rows[index]
            return True
    return False


def configuration_combinations(configuration_set: dict) -> list[dict]:
    """Extract row-wise feature selections from a wide-layout configuration set.

    Long-layout paste data lists independent feature/value vocabularies and does
    not encode which values co-occurred on a product row, so it intentionally
    returns no combinations rather than fabricating pairings.
    """
    if configuration_set.get("layout") != "wide":
        return []
    grid = configuration_set.get("grid") or []
    header_row = int(configuration_set.get("header_row", -1))
    columns = configuration_set.get("columns") or {}
    if header_row < 0 or header_row >= len(grid) or "prefix" not in columns:
        return []

    features, _metadata = feature_groups(grid[header_row], columns)
    first_data = header_row + 1
    labels: dict[int, str] = {}
    if first_data < len(grid):
        sub = grid[first_data]
        cells = {i: _norm_header(cell) for i, cell in enumerate(sub) if cell.strip()}
        prefix_col = columns["prefix"]
        prefix_cell = sub[prefix_col].strip() if prefix_col < len(sub) else ""
        if cells and not prefix_cell and all(value in SUBLABELS for value in cells.values()):
            labels = {i: ("code" if "code" in value else "description") for i, value in cells.items()}
            first_data += 1

    def cell(row, index):
        return row[index].strip() if index is not None and index < len(row) else ""

    groups = []
    for name, first, last in features:
        if last - first > 1:
            continue
        span = [first] if first == last else [first, last]
        desc_col, code_col = span[0], (span[1] if len(span) == 2 else None)
        if len(span) == 2 and labels.get(span[0]) == "code" and labels.get(span[1]) == "description":
            desc_col, code_col = span[1], span[0]
        groups.append((name, desc_col, code_col))

    prefix = ""
    combinations = []
    for index in range(first_data, len(grid)):
        row = grid[index]
        if not any(cell_value.strip() for cell_value in row):
            continue
        supplied_prefix = cell(row, columns["prefix"])
        if supplied_prefix:
            prefix = supplied_prefix
        if not prefix:
            continue
        selections = {}
        for name, desc_col, code_col in groups:
            description = cell(row, desc_col)
            code = cell(row, code_col)
            if description or code:
                selections[name] = {"description": description, "code": code}
        if selections:
            combinations.append({
                "row": index + 1,
                "product_prefix": prefix,
                "selections": selections,
            })
    return combinations
