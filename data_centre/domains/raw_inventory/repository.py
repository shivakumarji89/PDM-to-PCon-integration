"""Bulk, paginated persistence for the unstandardised OCD option/value inventory."""
from __future__ import annotations
import json
from dataclasses import asdict
from datetime import datetime, timezone
from data_centre.domains.raw_inventory.models import RawOptionValueRecord

_COLUMNS = (
    "source_key", "source_system", "manufacturer", "program", "series_id",
    "series_name", "article_nr", "property_class_id", "property_id",
    "property_text_id", "property_name", "option_id", "option_text_id",
    "option_name", "option_value_id", "option_value_text_id", "option_value",
    "source_path",
)

class RawOptionValueInventoryRepository:
    """Stores every source occurrence; it never deduplicates by display text."""
    def __init__(self, database):
        self.database = database

    def upsert_many(self, records, *, batch_size: int = 2000) -> dict:
        batch_size = max(1, min(int(batch_size), 10000))
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        sql = f"""INSERT INTO raw_option_value_inventory
            ({', '.join(_COLUMNS)}, first_seen_at, last_seen_at, is_active)
            VALUES ({', '.join('?' for _ in _COLUMNS)}, ?, ?, 1)
            ON CONFLICT(source_key) DO UPDATE SET
            {', '.join(f'{c}=excluded.{c}' for c in _COLUMNS if c != 'source_key')},
            last_seen_at=excluded.last_seen_at, is_active=1"""
        inserted = updated = 0
        batch = []
        def flush(connection, rows):
            nonlocal inserted, updated
            keys = [record.source_key for record in rows]
            existing = set()
            # Keep SELECT batches below SQLite's parameter limit.
            for start in range(0, len(keys), 900):
                chunk = keys[start:start + 900]
                placeholders = ", ".join("?" for _ in chunk)
                existing.update(row["source_key"] for row in connection.execute(
                    f"SELECT source_key FROM raw_option_value_inventory WHERE source_key IN ({placeholders})", chunk
                ).fetchall())
            payload = []
            for record in rows:
                values = asdict(record)
                payload.append(tuple(values.get(column, "") for column in _COLUMNS) + (now, now))
            connection.executemany(sql, payload)
            updated += sum(1 for key in keys if key in existing)
            inserted += len(keys) - len(existing)
        with self.database.transaction() as connection:
            for record in records:
                if not isinstance(record, RawOptionValueRecord):
                    raise TypeError("records must contain RawOptionValueRecord instances")
                if not record.source_key.strip():
                    raise ValueError("source_key must not be empty")
                batch.append(record)
                if len(batch) >= batch_size:
                    flush(connection, batch); batch.clear()
            if batch:
                flush(connection, batch)
        return {"inserted": inserted, "updated": updated, "total_processed": inserted + updated}

    def mark_scope_absent(self, source_system: str, series_id: str, seen_keys: set[str]) -> int:
        """Mark missing records inactive only after a complete successful scope scan."""
        with self.database.transaction() as connection:
            rows = connection.execute(
                "SELECT source_key FROM raw_option_value_inventory WHERE source_system=? AND series_id=? AND is_active=1",
                (source_system, series_id),
            ).fetchall()
            missing = [row["source_key"] for row in rows if row["source_key"] not in seen_keys]
            if missing:
                connection.executemany(
                    "UPDATE raw_option_value_inventory SET is_active=0 WHERE source_key=?",
                    [(key,) for key in missing],
                )
            return len(missing)

    def list_page(self, *, limit: int = 500, offset: int = 0, search: str = "",
                  manufacturer: str = "", program: str = "", series_id: str = "",
                  active_only: bool = True) -> dict:
        limit = max(1, min(int(limit), 2000)); offset = max(0, int(offset))
        clauses, params = [], []
        if active_only: clauses.append("is_active=1")
        for column, value in (("manufacturer", manufacturer), ("program", program), ("series_id", series_id)):
            if value: clauses.append(f"{column}=?"); params.append(value)
        if search:
            clauses.append("(property_name LIKE ? OR option_name LIKE ? OR option_value LIKE ? OR article_nr LIKE ?)")
            term = f"%{search}%"; params.extend([term] * 4)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.read_connection() as connection:
            total = int(connection.execute("SELECT COUNT(*) FROM raw_option_value_inventory" + where, params).fetchone()[0])
            rows = connection.execute(
                "SELECT " + ", ".join(_COLUMNS) + ", first_seen_at, last_seen_at, is_active "
                "FROM raw_option_value_inventory" + where + " ORDER BY manufacturer, program, series_name, article_nr, property_id, option_id, option_value_id LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "limit": limit, "offset": offset, "rows": [dict(row) for row in rows]}

    @staticmethod
    def _review_column(category: str) -> str:
        columns = {
            "property_name": "property_name",
            "option_name": "option_name",
            "option_value": "option_value",
        }
        try:
            return columns[category]
        except KeyError as error:
            raise ValueError(f"Unsupported review category: {category}") from error

    def list_grouped_text(self, *, category: str = "option_value", search: str = "",
                          limit: int = 500, offset: int = 0,
                          active_only: bool = True) -> dict:
        """Group exact display text for analysis; source occurrences remain untouched."""
        column = self._review_column(category)
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses = [f"trim({column}) <> ''"]
        params = []
        if active_only:
            clauses.append("is_active=1")
        if search:
            clauses.append(f"{column} LIKE ?")
            params.append(f"%{search}%")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                f"SELECT COUNT(*) FROM (SELECT {column} FROM raw_option_value_inventory{where} GROUP BY {column})",
                params,
            ).fetchone()[0])
            rows = connection.execute(
                f"""SELECT {column} AS text_value,
                    COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT series_id) AS series_count,
                    COUNT(DISTINCT article_nr) AS article_count,
                    COUNT(DISTINCT manufacturer || '|' || program || '|' || property_id) AS property_count
                    FROM raw_option_value_inventory{where}
                    GROUP BY {column}
                    ORDER BY occurrence_count DESC, text_value COLLATE NOCASE
                    LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "limit": limit, "offset": offset,
                "rows": [dict(row) for row in rows]}

    def list_text_occurrences(self, *, category: str, text_value: str,
                              limit: int = 500, offset: int = 0,
                              active_only: bool = True) -> dict:
        """Return the original source rows behind one exact grouped text value."""
        column = self._review_column(category)
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses = [f"{column}=?"]
        params = [text_value]
        if active_only:
            clauses.append("is_active=1")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                f"SELECT COUNT(*) FROM raw_option_value_inventory{where}", params
            ).fetchone()[0])
            rows = connection.execute(
                "SELECT " + ", ".join(_COLUMNS) + ", first_seen_at, last_seen_at, is_active "
                "FROM raw_option_value_inventory" + where +
                " ORDER BY manufacturer, program, series_name, article_nr, property_id, option_id, option_value_id "
                "LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return {"total": total, "limit": limit, "offset": offset,
                "rows": [dict(row) for row in rows]}

    def get_text_group_statistics(self, *, category: str, text_value: str,
                                   active_only: bool = True) -> dict | None:
        column = self._review_column(category)
        clauses = [f'{column}=?']
        params = [text_value]
        if active_only:
            clauses.append('is_active=1')
        where = ' WHERE ' + ' AND '.join(clauses)
        with self.database.read_connection() as connection:
            row = connection.execute(
                f'''SELECT COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT series_id) AS series_count,
                    COUNT(DISTINCT article_nr) AS article_count,
                    COUNT(DISTINCT manufacturer || '|' || program || '|' || property_id) AS property_count
                    FROM raw_option_value_inventory{where}''', params,
            ).fetchone()
        if not row or not row['occurrence_count']:
            return None
        return dict(row)
    def list_text_coverage(self, *, category: str, text_value: str,
                           active_only: bool = True) -> list[dict]:
        """Show exactly which manufacturer/program/series scopes contain a text."""
        column = self._review_column(category)
        clauses = [f"{column}=?"]
        params = [text_value]
        if active_only:
            clauses.append("is_active=1")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            rows = connection.execute(
                f"""SELECT manufacturer, program, series_id, series_name,
                    COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT article_nr) AS article_count
                    FROM raw_option_value_inventory{where}
                    GROUP BY manufacturer, program, series_id, series_name
                    ORDER BY manufacturer, program, series_name, series_id""",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_text_variants(self, *, category: str = "option_value",
                           search: str = "", limit: int = 500,
                           offset: int = 0, active_only: bool = True) -> dict:
        """Find case/outer-whitespace variants; does not use fuzzy matching or merge rows."""
        column = self._review_column(category)
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        clauses = [f"trim({column}) <> ''"]
        params = []
        if active_only:
            clauses.append("is_active=1")
        if search:
            clauses.append(f"{column} LIKE ?")
            params.append(f"%{search}%")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                f"""SELECT COUNT(*) FROM (
                    SELECT lower(trim({column})) AS normalized_text
                    FROM raw_option_value_inventory{where}
                    GROUP BY lower(trim({column}))
                    HAVING COUNT(DISTINCT {column}) > 1
                )""", params,
            ).fetchone()[0])
            rows = connection.execute(
                f"""SELECT lower(trim({column})) AS normalized_text,
                    COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT {column}) AS variant_count
                    FROM raw_option_value_inventory{where}
                    GROUP BY lower(trim({column}))
                    HAVING COUNT(DISTINCT {column}) > 1
                    ORDER BY variant_count DESC, occurrence_count DESC, normalized_text
                    LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            ).fetchall()
            result = []
            for row in rows:
                variants = connection.execute(
                    f"""SELECT {column} AS text_value, COUNT(*) AS occurrence_count,
                        COUNT(DISTINCT series_id) AS series_count
                        FROM raw_option_value_inventory{where}
                        AND lower(trim({column}))=?
                        GROUP BY {column}
                        ORDER BY occurrence_count DESC, text_value COLLATE NOCASE""",
                    (*params, row["normalized_text"]),
                ).fetchall()
                result.append({
                    **dict(row),
                    "variants": [dict(variant) for variant in variants],
                })
        return {"total": total, "limit": limit, "offset": offset, "rows": result}

    def analysis_overview(self, *, active_only: bool = True) -> dict:
        """Return inventory-wide quality and pattern counts without changing source rows."""
        active = " WHERE is_active=1" if active_only else ""
        with self.database.read_connection() as connection:
            base = connection.execute(
                f"""SELECT COUNT(*) AS occurrences,
                    COUNT(DISTINCT series_id) AS series_count,
                    SUM(CASE WHEN trim(property_name)='' THEN 1 ELSE 0 END) AS blank_property_names,
                    SUM(CASE WHEN trim(option_name)='' THEN 1 ELSE 0 END) AS blank_option_names,
                    SUM(CASE WHEN trim(option_value)='' THEN 1 ELSE 0 END) AS blank_option_values,
                    SUM(CASE WHEN trim(property_id)='' THEN 1 ELSE 0 END) AS missing_property_ids,
                    SUM(CASE WHEN trim(option_id)='' THEN 1 ELSE 0 END) AS missing_option_ids
                    FROM raw_option_value_inventory{active}"""
            ).fetchone()
            exact = connection.execute(
                f"""SELECT COUNT(*) FROM (
                    SELECT option_value FROM raw_option_value_inventory{active}
                    AND trim(option_value)<>''
                    GROUP BY option_value HAVING COUNT(*)>1
                )"""
                if active else
                """SELECT COUNT(*) FROM (
                    SELECT option_value FROM raw_option_value_inventory
                    WHERE trim(option_value)<>''
                    GROUP BY option_value HAVING COUNT(*)>1
                )"""
            ).fetchone()[0]
            variants = connection.execute(
                f"""SELECT COUNT(*) FROM (
                    SELECT lower(trim(option_value)) AS norm
                    FROM raw_option_value_inventory{active}
                    {"AND" if active_only else "WHERE"} trim(option_value)<>''
                    GROUP BY lower(trim(option_value))
                    HAVING COUNT(DISTINCT option_value)>1
                )"""
            ).fetchone()[0]
            context_reuse = connection.execute(
                f"""SELECT COUNT(*) FROM (
                    SELECT option_value FROM raw_option_value_inventory{active}
                    {"AND" if active_only else "WHERE"} trim(option_value)<>''
                    GROUP BY option_value
                    HAVING COUNT(DISTINCT property_id || '|' || option_id)>1
                )"""
            ).fetchone()[0]
        result = dict(base)
        result.update({
            "exact_duplicate_text_groups": int(exact or 0),
            "case_spacing_variant_groups": int(variants or 0),
            "multi_relationship_text_groups": int(context_reuse or 0),
        })
        for key in ("blank_property_names", "blank_option_names", "blank_option_values",
                    "missing_property_ids", "missing_option_ids"):
            result[key] = int(result.get(key) or 0)
        return result

    def list_analysis_groups(self, *, pattern: str = "exact_duplicates",
                             category: str = "option_value", search: str = "",
                             limit: int = 500, offset: int = 0,
                             active_only: bool = True) -> dict:
        """List conservative analysis candidates; this method never merges or maps."""
        column = self._review_column(category)
        limit = max(1, min(int(limit), 2000))
        offset = max(0, int(offset))
        if pattern not in {"exact_duplicates", "case_spacing_variants", "multi_relationship"}:
            raise ValueError(f"Unsupported analysis pattern: {pattern}")
        clauses = [f"trim({column})<>''"]
        params = []
        if active_only:
            clauses.append("is_active=1")
        if search:
            clauses.append(f"{column} LIKE ?")
            params.append(f"%{search}%")
        where = " WHERE " + " AND ".join(clauses)
        if pattern == "exact_duplicates":
            group_expr = column
            having = "COUNT(*)>1"
            select_extra = ""
            order = "occurrence_count DESC, text_value COLLATE NOCASE"
        elif pattern == "case_spacing_variants":
            group_expr = f"lower(trim({column}))"
            having = f"COUNT(DISTINCT {column})>1"
            select_extra = f", COUNT(DISTINCT {column}) AS variant_count"
            order = "variant_count DESC, occurrence_count DESC, text_value COLLATE NOCASE"
        else:
            group_expr = column
            having = "COUNT(DISTINCT property_id || '|' || option_id)>1"
            select_extra = ", COUNT(DISTINCT property_id || '|' || option_id) AS relationship_count"
            order = "relationship_count DESC, occurrence_count DESC, text_value COLLATE NOCASE"
        with self.database.read_connection() as connection:
            total = int(connection.execute(
                f"""SELECT COUNT(*) FROM (
                    SELECT {group_expr} FROM raw_option_value_inventory{where}
                    GROUP BY {group_expr} HAVING {having}
                )""", params,
            ).fetchone()[0])
            rows = connection.execute(
                f"""SELECT {group_expr} AS group_key, MIN({column}) AS text_value,
                    COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT series_id) AS series_count,
                    COUNT(DISTINCT article_nr) AS article_count
                    {select_extra}
                    FROM raw_option_value_inventory{where}
                    GROUP BY {group_expr} HAVING {having}
                    ORDER BY {order} LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            ).fetchall()
            output = []
            for row in rows:
                item = dict(row)
                if pattern == "case_spacing_variants":
                    variant_rows = connection.execute(
                        f"""SELECT {column} AS source_text, COUNT(*) AS occurrences
                            FROM raw_option_value_inventory{where}
                            AND {group_expr}=?
                            GROUP BY {column} ORDER BY occurrences DESC, source_text COLLATE NOCASE""",
                        (*params, item["group_key"]),
                    ).fetchall()
                    item["variants"] = [dict(value) for value in variant_rows]
                output.append(item)
        return {"total": total, "rows": output, "limit": limit, "offset": offset}

    def list_text_comparison_candidates(self, *, category: str = "option_value",
                                        search: str = "", active_only: bool = True,
                                        limit: int = 3000) -> list[dict]:
        """Return distinct labels matching a seed or its character fragments.

        Fragment retrieval admits likely spelling variants (e.g. a one-character
        typo) that a literal substring search would miss. The result is bounded.
        """
        column = self._review_column(category)
        search = (search or "").strip()
        if not search:
            raise ValueError("Enter a search term to compare related source text.")
        limit = max(2, min(int(limit), 10000))
        compact = "".join(char for char in search.casefold() if char.isalnum())
        fragments = {search}
        alias_queries = {
            "rh": "right hand", "lh": "left hand", "assy": "assembly",
            "alum": "aluminium", "alu": "aluminium", "ss": "stainless steel",
            "qty": "quantity",
        }
        expanded_search = alias_queries.get(compact)
        if expanded_search:
            fragments.add(expanded_search)
        if len(compact) >= 3:
            fragments.update(compact[index:index + 3] for index in range(len(compact) - 2))
        elif len(compact) == 2:
            fragments.add(compact)
        like_clauses = [f"{column} LIKE ?" for _ in fragments]
        clauses = [f"trim({column})<>''", "(" + " OR ".join(like_clauses) + ")"]
        params = [f"%{fragment}%" for fragment in sorted(fragments)]
        if active_only:
            clauses.append("is_active=1")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            rows = connection.execute(
                f"""SELECT {column} AS text_value,
                    COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT series_id) AS series_count,
                    COUNT(DISTINCT article_nr) AS article_count
                    FROM raw_option_value_inventory{where}
                    GROUP BY {column}
                    ORDER BY occurrence_count DESC, text_value COLLATE NOCASE
                    LIMIT ?""",
                (*params, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_text_comparison_context(self, *, category: str, text_value: str,
                                    active_only: bool = True, limit: int = 500) -> dict:
        """Return bounded source lineage for one exact candidate label."""
        column = self._review_column(category)
        limit = max(1, min(int(limit), 2000))
        clauses = [f"{column}=?"]
        params = [text_value]
        if active_only:
            clauses.append("is_active=1")
        where = " WHERE " + " AND ".join(clauses)
        with self.database.read_connection() as connection:
            summary = connection.execute(
                f"""SELECT COUNT(*) AS occurrence_count,
                    COUNT(DISTINCT manufacturer || '|' || program) AS manufacturer_program_count,
                    COUNT(DISTINCT series_id) AS series_count,
                    COUNT(DISTINCT article_nr) AS article_count,
                    COUNT(DISTINCT property_id) AS property_count,
                    COUNT(DISTINCT option_id) AS option_count
                    FROM raw_option_value_inventory{where}""", params,
            ).fetchone()
            rows = connection.execute(
                f"""SELECT manufacturer, program, series_name, series_id, article_nr,
                    property_class_id, property_id, property_name, option_id, option_name,
                    option_value_id, option_value_text_id, source_path
                    FROM raw_option_value_inventory{where}
                    ORDER BY manufacturer, program, series_name, article_nr, property_id, option_id
                    LIMIT ?""", (*params, limit),
            ).fetchall()
        return {
            "summary": dict(summary) if summary else {},
            "rows": [dict(row) for row in rows],
            "sample_limit": limit,
        }

    def statistics(self) -> dict:
        with self.database.read_connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total, SUM(is_active) AS active, COUNT(DISTINCT series_id) AS series "
                "FROM raw_option_value_inventory"
            ).fetchone()
        return {"total": int(row["total"] or 0), "active": int(row["active"] or 0),
                "inactive": int((row["total"] or 0) - (row["active"] or 0)), "series": int(row["series"] or 0)}
