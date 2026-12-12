"""Validated Excel exchange for the Text Master domain."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import uuid

# openpyxl (and numpy behind it) is imported inside the two Excel methods: importing it here cost ~1-4 s on the
# GUI thread at application start, because the Text page imports this module while it is being built.

from data_centre.domains.text_master.models import TextCategory, TextMasterStatus
from data_centre.domains.text_master.repository import TextMasterRepository


HEADERS = ("Master Text ID", "Category", "English Text", "Status", "Revision")
CATEGORY_LABELS = {
    "property name": TextCategory.PROPERTY_NAME.value,
    "property value": TextCategory.PROPERTY_VALUE.value,
    "option name": TextCategory.OPTION_NAME.value,
    "option value": TextCategory.OPTION_VALUE.value,
}
CATEGORY_LABELS.update({value: value for value in [item.value for item in TextCategory]})


@dataclass(frozen=True, slots=True)
class ImportRow:
    row_number: int
    master_text_id: str
    category: str
    english_text: str
    action: str
    expected_revision: int | None


@dataclass(frozen=True, slots=True)
class ImportIssue:
    row_number: int
    message: str


@dataclass(frozen=True, slots=True)
class TextMasterImportPreview:
    source_path: str
    rows: tuple[ImportRow, ...]
    issues: tuple[ImportIssue, ...]

    @property
    def new_count(self) -> int:
        return sum(row.action == "create" for row in self.rows)

    @property
    def update_count(self) -> int:
        return sum(row.action == "update" for row in self.rows)

    @property
    def unchanged_count(self) -> int:
        return sum(row.action == "unchanged" for row in self.rows)

    @property
    def can_commit(self) -> bool:
        return bool(self.rows) and not self.issues


class TextMasterExchangeService:
    """Excel round-trip with stable IDs, preview validation, and atomic commit."""
    def __init__(self, database):
        self.database = database
        self.repository = TextMasterRepository(database)

    def export_excel(self, path: str | Path) -> Path:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter

        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        entries = self.repository.list_entries()
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Text Master"
        sheet.append(HEADERS)
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="33404F")
        for entry in entries:
            sheet.append([
                entry.master_text_id, entry.category.value, entry.english_text,
                entry.status.value, entry.revision,
            ])
            # Treat all user-authored text as literal strings, not formulas.
            for column in (1, 2, 3, 4):
                sheet.cell(sheet.max_row, column).data_type = "s"
        widths = (38, 22, 60, 16, 12)
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        workbook.save(destination)
        return destination

    def preview_import(self, path: str | Path) -> TextMasterImportPreview:
        from openpyxl import load_workbook

        source = Path(path)
        workbook = load_workbook(source, read_only=True, data_only=False)
        try:
            sheet = workbook["Text Master"] if "Text Master" in workbook.sheetnames else workbook.active
            iterator = sheet.iter_rows(values_only=False)
            header_cells = next(iterator, None)
            if not header_cells:
                return TextMasterImportPreview(str(source), (), (ImportIssue(1, "Workbook is empty."),))
            headers = {}
            for index, cell in enumerate(header_cells):
                if cell.value is not None:
                    headers[str(cell.value).strip().casefold()] = index
            required = {"category", "english text"}
            missing = required - set(headers)
            if missing:
                return TextMasterImportPreview(
                    str(source), (), (ImportIssue(1, "Missing required columns: " + ", ".join(sorted(missing))),)
                )
            rows: list[ImportRow] = []
            issues: list[ImportIssue] = []
            seen_ids: set[str] = set()
            seen_text: set[tuple[str, str]] = set()
            for row_number, cells in enumerate(iterator, start=2):
                values = [cell.value for cell in cells]
                if not any(value is not None for value in values):
                    continue
                for column_name in ("master text id", "category", "english text"):
                    index = headers.get(column_name)
                    if index is not None and index < len(cells) and cells[index].data_type == "f":
                        issues.append(ImportIssue(row_number, f"Formula is not allowed in {column_name}."))
                if issues and issues[-1].row_number == row_number:
                    continue
                raw_id = values[headers["master text id"]] if "master text id" in headers and headers["master text id"] < len(values) else None
                raw_category = values[headers["category"]] if headers["category"] < len(values) else None
                raw_text = values[headers["english text"]] if headers["english text"] < len(values) else None
                category_key = str(raw_category).strip().casefold() if raw_category is not None else ""
                category = CATEGORY_LABELS.get(category_key)
                text = raw_text.strip() if isinstance(raw_text, str) else ""
                entry_id = str(raw_id).strip() if raw_id is not None else ""
                if not category:
                    issues.append(ImportIssue(row_number, f"Unknown or missing category: {raw_category!r}."))
                    continue
                if not text:
                    issues.append(ImportIssue(row_number, "English Text must contain a non-empty string."))
                    continue
                if not entry_id:
                    entry_id = str(uuid.uuid4())
                if entry_id in seen_ids:
                    issues.append(ImportIssue(row_number, f"Duplicate Master Text ID in workbook: {entry_id}."))
                    continue
                seen_ids.add(entry_id)
                text_key = (category, text)
                if text_key in seen_text:
                    issues.append(ImportIssue(row_number, f"Duplicate category/text combination in workbook: {text!r}."))
                    continue
                seen_text.add(text_key)
                current = self.repository.get(entry_id)
                if current is not None:
                    if current.category.value != category:
                        issues.append(ImportIssue(row_number, "Master Text ID already exists under a different category."))
                        continue
                    if current.status is TextMasterStatus.ARCHIVED and current.english_text != text:
                        issues.append(ImportIssue(row_number, "Archived entries cannot be changed by Excel import."))
                        continue
                    if current.english_text == text:
                        action = "unchanged"
                    else:
                        duplicate = self.repository.find_by_category_text(category, text)
                        if duplicate is not None and duplicate.master_text_id != entry_id:
                            issues.append(ImportIssue(
                                row_number,
                                f"English text already belongs to another Master Text ID ({duplicate.master_text_id}).",
                            ))
                            continue
                        action = "update"
                    rows.append(ImportRow(row_number, entry_id, category, text, action, current.revision))
                    continue
                duplicate = self.repository.find_by_category_text(category, text)
                if duplicate is not None:
                    issues.append(ImportIssue(
                        row_number,
                        f"Text already exists with a different Master Text ID ({duplicate.master_text_id}).",
                    ))
                    continue
                rows.append(ImportRow(row_number, entry_id, category, text, "create", None))
            return TextMasterImportPreview(str(source), tuple(rows), tuple(issues))
        finally:
            workbook.close()

    def commit_import(self, preview: TextMasterImportPreview, actor: str = "Excel Import") -> dict:
        if not preview.can_commit:
            raise ValueError("Import preview contains validation issues or no importable rows.")
        created = updated = unchanged = 0
        backup_path = None
        if preview.new_count or preview.update_count:
            backup_path = self.database.create_backup("pre-import")
        from data_centre.domains.text_master.repository import _audit, _now
        with self.database.transaction() as connection:
            for item in preview.rows:
                if item.action == "unchanged":
                    unchanged += 1
                    continue
                if item.action == "create":
                    now = _now()
                    connection.execute(
                        """INSERT INTO text_master_entries
                           (master_text_id, category, english_text, comparison_key, status,
                            created_at, updated_at, created_by, updated_by, revision)
                           VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, 1)""",
                        (item.master_text_id, item.category, item.english_text, item.english_text,
                         now, now, actor, actor),
                    )
                    after = {
                        "master_text_id": item.master_text_id, "category": item.category,
                        "english_text": item.english_text, "comparison_key": item.english_text,
                        "status": "draft", "created_at": now, "updated_at": now,
                        "created_by": actor, "updated_by": actor, "revision": 1,
                    }
                    _audit(connection, item.master_text_id, "created_by_excel_import", None, after, actor)
                    created += 1
                elif item.action == "update":
                    before_row = connection.execute(
                        "SELECT * FROM text_master_entries WHERE master_text_id = ?",
                        (item.master_text_id,),
                    ).fetchone()
                    if before_row is None or int(before_row["revision"]) != item.expected_revision:
                        raise RuntimeError(
                            f"Text Master entry {item.master_text_id} changed after preview. Re-run the preview."
                        )
                    before = dict(before_row)
                    now = _now()
                    cursor = connection.execute(
                        """UPDATE text_master_entries
                           SET english_text = ?, comparison_key = ?, status = CASE WHEN status = 'approved' THEN 'draft' ELSE status END, updated_at = ?, updated_by = ?, revision = revision + 1
                           WHERE master_text_id = ? AND revision = ?""",
                        (item.english_text, item.english_text, now, actor,
                         item.master_text_id, item.expected_revision),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError(
                            f"Text Master entry {item.master_text_id} changed during import. Re-run the preview."
                        )
                    after_row = connection.execute(
                        "SELECT * FROM text_master_entries WHERE master_text_id = ?",
                        (item.master_text_id,),
                    ).fetchone()
                    _audit(connection, item.master_text_id, "english_text_updated_by_excel_import",
                           before, dict(after_row), actor)
                    updated += 1
        return {
            "created": created,
            "updated": updated,
            "unchanged": unchanged,
            "backup_path": str(backup_path) if backup_path is not None else None,
        }
