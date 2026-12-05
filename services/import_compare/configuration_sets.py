"""Storage helpers for independently pasted Import & Compare configuration sets.

A configuration set belongs to one Base Article and keeps its original clipboard
text/grid intact. Sets are deliberately not merged here; downstream derivation
must analyse each set independently before relation consolidation.
"""
from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from services.import_compare.parser import _norm_header, parse_sheet
from services.import_compare.wide_parser import SUBLABELS, feature_groups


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



def analyse_configuration_set(snapshot, set_id: str, decoded: dict | None = None) -> dict:
    """Derive dependencies from one wide set, without changing PDM or article-set data.

    Feature/property and value mappings must be unique. Unresolved rows are retained
    as review findings; they are never guessed or silently discarded.
    """
    from types import SimpleNamespace
    from models.article_set import ArticleSet, SetAttribute, SetValue
    from services.import_compare.parser import norm
    from services.engineering.property_dependency_derivation import derive_property_dependencies
    from services.engineering.exported_value_codes import class_value_codes, distinct_codes

    entry = get_configuration_set(snapshot, set_id)
    if entry is None:
        raise ValueError("Configuration set was not found.")
    if entry.get("issues"):
        entry["dependencies"] = []
        entry["review"] = [{
            "kind": "parse_review",
            "message": str(issue),
        } for issue in entry.get("issues", [])]
        entry["analysis_status"] = "Needs parse review"
        return entry

    if entry.get("layout") != "wide":
        entry["dependencies"] = []
        entry["review"] = [{
            "kind": "insufficient_evidence",
            "message": "Long-layout data lists vocabularies but does not preserve row-wise co-occurrence.",
        }]
        entry["analysis_status"] = "Needs row-wise configuration data"
        return entry

    combinations = configuration_combinations(entry)
    if not combinations:
        entry["dependencies"] = []
        entry["review"] = [{
            "kind": "insufficient_evidence",
            "message": "No usable row-wise combinations were found in this wide-layout set.",
        }]
        entry["analysis_status"] = "Insufficient evidence"
        return entry

    props = [p for p in (snapshot.properties or []) if p.id is not None]
    ordered = sorted(enumerate(props), key=lambda pair: (
        pair[1].display_order if pair[1].display_order is not None else pair[0], pair[0]))
    ordered_props = [p for _, p in ordered]
    rank = {str(p.id): i for i, p in enumerate(ordered_props)}
    prop_by_name = {}
    for prop in ordered_props:
        prop_by_name.setdefault(norm(prop.name), []).append(prop)

    review = []
    mapped_rows = []
    value_by_id = {}
    value_rank = {}
    for prop in ordered_props:
        for i, value in enumerate(prop.values or []):
            vid = str(value.id or "")
            if vid:
                value_by_id[vid] = (prop, value)
                value_rank[vid] = i

    for combination in combinations:
        article_id = f"{set_id}:{combination['row']}"
        selected = {}
        for feature_name, selection in combination["selections"].items():
            candidates = prop_by_name.get(norm(feature_name), [])
            if len(candidates) != 1:
                review.append({
                    "kind": "property_mapping",
                    "row": combination["row"],
                    "feature": feature_name,
                    "message": "No exact unique PDM Attribute name match." if not candidates
                               else "Feature name matches multiple PDM Attributes.",
                })
                continue
            prop = candidates[0]
            code = str(selection.get("code") or "").strip().replace("#", "")
            description = str(selection.get("description") or "").strip()
            matches = []
            if code:
                matches = [v for v in (prop.values or [])
                           if str(getattr(v, "code", "") or "").strip().replace("#", "") == code]
            if len(matches) != 1 and description:
                desc_matches = [v for v in (prop.values or [])
                                if norm(getattr(v, "value", "")) == norm(description)]
                if code and matches and len(matches) == 1:
                    pass
                elif len(desc_matches) == 1:
                    matches = desc_matches
                else:
                    matches = desc_matches
            if len(matches) != 1:
                review.append({
                    "kind": "value_mapping",
                    "row": combination["row"],
                    "feature": feature_name,
                    "description": description,
                    "code": code,
                    "message": "No exact unique PDM value match." if not matches
                               else "Selection matches multiple PDM values.",
                })
                continue
            value = matches[0]
            selected[str(prop.id)] = (str(value.id), value)
        mapped_rows.append((article_id, selected))

    if review:
        # Do not derive from a partial row: a missing feature could create false
        # exclusions, so any unresolved mapping blocks inference for this set.
        entry["dependencies"] = []
        entry["review"] = review
        entry["analysis_status"] = "Needs mapping review"
        return entry

    article_ids = [aid for aid, _ in mapped_rows]
    attributes = []
    for prop in ordered_props:
        by_value = {}
        for aid, selected in mapped_rows:
            if str(prop.id) in selected:
                vid, value = selected[str(prop.id)]
                by_value.setdefault(vid, {"value": value, "articles": []})["articles"].append(aid)
        if by_value:
            attributes.append(SetAttribute(
                id=str(prop.id), name=prop.name or "",
                values=[SetValue(
                    id=vid,
                    value=str(getattr(item["value"], "value", "") or ""),
                    code=str(getattr(item["value"], "code", "") or ""),
                    article_ids=item["articles"],
                ) for vid, item in by_value.items()],
            ))
    synthetic_set = ArticleSet(
        id=f"import-compare:{set_id}",
        base_code=str(entry.get("base_article") or ""),
        article_ids=article_ids,
        properties=attributes,
    )
    synthetic_snapshot = SimpleNamespace(article_sets=[synthetic_set])

    class_codes = class_value_codes(snapshot)
    decoded = decoded or {}

    def token_of(prop_id, value_id):
        found = value_by_id.get(value_id)
        if found is None or str(found[0].id) != prop_id:
            return ""
        codes = distinct_codes(class_codes, prop_id, value_id)
        if len(codes) > 1:
            return ""
        code = next(iter(codes)) if codes else (
            str(getattr(found[1], "code", "") or "").strip()
            or decoded.get(prop_id, {}).get(value_id, "")
        )
        return str(code or "").replace("#", "").strip()

    def value_text(value_id):
        found = value_by_id.get(value_id)
        return str(getattr(found[1], "value", "") or "") if found else ""

    derived = derive_property_dependencies(
        synthetic_snapshot,
        rank,
        token_of,
        value_rank,
        groups={str(entry.get("base_article") or ""): set(article_ids)},
        value_text=value_text,
    )
    dependencies = [{
        "dependent_id": dep.dependent_id,
        "value_ids": list(dep.value_ids),
        "conditions": [
            {"parent_id": parent_id, "value_ids": list(parent_values)}
            for parent_id, parent_values in dep.conditions
        ],
        "base_article": str(entry.get("base_article") or ""),
        "set_id": set_id,
        "set_name": str(entry.get("name") or ""),
    } for dep in derived.dependencies]
    mirror_review = [{
        "kind": "one_to_one_mirror",
        "dependent_id": dep_id,
        "parent_id": parent_id,
        "base_article": group,
        "pairs": [{"dependent_value_id": d, "parent_value_id": p} for d, p in pairs],
    } for dep_id, parent_id, group, pairs in derived.review]
    entry["dependencies"] = dependencies
    entry["review"] = mirror_review
    entry["analysis_status"] = "Analysed" if dependencies else "No dependency found"
    entry["analysed_rows"] = len(mapped_rows)
    return entry


def consolidated_configuration_dependencies(snapshot, base_article: str | None = None) -> dict:
    """Consolidate identical signatures after per-set analysis; expose conflicts."""
    rows = list_configuration_sets(snapshot, base_article)
    buckets = {}
    for entry in rows:
        if entry.get("analysis_status") != "Analysed":
            continue
        for dep in entry.get("dependencies") or []:
            signature = (
                dep["dependent_id"],
                tuple(sorted(dep["value_ids"])),
                tuple((c["parent_id"], tuple(sorted(c["value_ids"])))
                      for c in dep["conditions"]),
            )
            buckets.setdefault(signature, []).append(dep)
    consolidated = []
    conflicts = []
    by_value = {}
    for signature, evidence in buckets.items():
        dependent_id, value_ids, conditions = signature
        item = {
            "dependent_id": dependent_id,
            "value_ids": list(value_ids),
            "conditions": [
                {"parent_id": pid, "value_ids": list(vids)} for pid, vids in conditions
            ],
            "source_sets": sorted({d["set_id"] for d in evidence}),
            "base_articles": sorted({d["base_article"] for d in evidence}),
        }
        consolidated.append(item)
        for value_id in value_ids:
            by_value.setdefault((dependent_id, value_id), []).append(item)
    for (dependent_id, value_id), variants in by_value.items():
        condition_signatures = {
            tuple((c["parent_id"], tuple(c["value_ids"])) for c in item["conditions"])
            for item in variants
        }
        if len(condition_signatures) > 1:
            conflicts.append({
                "dependent_id": dependent_id,
                "value_ids": [value_id],
                "alternatives": variants,
                "message": "Different conditions were derived for the same dependent value; manual review required.",
            })
    return {"dependencies": consolidated, "conflicts": conflicts}
