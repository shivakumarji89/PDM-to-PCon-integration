"""Validated Text Master use cases; no UI, Snapshot, or MDB dependencies."""
from __future__ import annotations
from data_centre.domains.text_master.models import TextCategory, TextMasterStatus
from data_centre.domains.text_master.repository import TextMasterRepository
from data_centre.domains.text_master.exchange import TextMasterExchangeService

class InvalidTextEntryError(ValueError):
    pass
class DuplicateTextError(ValueError):
    pass
class ConcurrencyError(RuntimeError):
    pass

class TextMasterService:
    """Application service for draft, approval, exact lookup, and archival."""
    def __init__(self, database):
        self.database = database
        self.database.initialize()
        self.repository = TextMasterRepository(database)
        self.exchange = TextMasterExchangeService(database)

    @staticmethod
    def _category(value) -> TextCategory:
        try:
            return value if isinstance(value, TextCategory) else TextCategory(value)
        except (TypeError, ValueError) as error:
            raise InvalidTextEntryError(f"Unsupported Text Master category: {value!r}") from error

    @staticmethod
    def _text(value: str) -> str:
        if not isinstance(value, str):
            raise InvalidTextEntryError("English text must be a string.")
        cleaned = value.strip()
        if not cleaned:
            raise InvalidTextEntryError("English text cannot be empty or whitespace only.")
        return cleaned

    @staticmethod
    def _actor(actor: str | None) -> str:
        return str(actor).strip() if actor is not None and str(actor).strip() else "system"

    def create_draft(self, category, english_text: str, actor: str | None = None):
        category_value = self._category(category)
        text = self._text(english_text)
        try:
            return self.repository.create(category_value.value, text, text, self._actor(actor))
        except Exception as error:
            if "UNIQUE constraint failed: text_master_entries.category, text_master_entries.comparison_key" in str(error):
                raise DuplicateTextError(f"A Text Master entry already exists for {category_value.value}: {text!r}.") from error
            raise

    def get(self, master_text_id: str):
        return self.repository.get(master_text_id)

    def list_entries(self, category=None, status=None, search: str | None = None):
        category_value = self._category(category).value if category is not None else None
        status_value = None
        if status is not None:
            try:
                status_value = (status if isinstance(status, TextMasterStatus) else TextMasterStatus(status)).value
            except (TypeError, ValueError) as error:
                raise InvalidTextEntryError(f"Unsupported Text Master status: {status!r}") from error
        return self.repository.list_entries(category_value, status_value, search)

    def find_approved_exact(self, category, english_text: str):
        category_value = self._category(category)
        text = self._text(english_text)
        return self.repository.find_approved_exact(category_value.value, text)

    def update_english_text(self, master_text_id: str, english_text: str, expected_revision: int, actor: str | None = None):
        text = self._text(english_text)
        try:
            result = self.repository.update_english_text(master_text_id, text, text, self._actor(actor), expected_revision)
        except Exception as error:
            if "UNIQUE constraint failed: text_master_entries.category, text_master_entries.comparison_key" in str(error):
                raise DuplicateTextError(f"Another entry already uses the English text {text!r} in this category.") from error
            raise
        if result is False:
            raise ConcurrencyError("The Text Master entry changed since it was loaded. Reload before saving.")
        if result is None:
            raise InvalidTextEntryError(f"Text Master entry not found: {master_text_id}")
        return result

    def approve(self, master_text_id: str, expected_revision: int, actor: str | None = None):
        current = self.repository.get(master_text_id)
        if current is None:
            raise InvalidTextEntryError(f"Text Master entry not found: {master_text_id}")
        if current.status is not TextMasterStatus.DRAFT:
            raise InvalidTextEntryError("Only draft Text Master entries can be approved.")
        return self._change_status(master_text_id, TextMasterStatus.APPROVED, expected_revision, actor)

    def archive(self, master_text_id: str, expected_revision: int, actor: str | None = None):
        current = self.repository.get(master_text_id)
        if current is None:
            raise InvalidTextEntryError(f"Text Master entry not found: {master_text_id}")
        if current.status is TextMasterStatus.ARCHIVED:
            raise InvalidTextEntryError("Text Master entry is already archived.")
        return self._change_status(master_text_id, TextMasterStatus.ARCHIVED, expected_revision, actor)

    def _change_status(self, master_text_id, status, expected_revision, actor):
        result = self.repository.set_status(master_text_id, status.value, self._actor(actor), expected_revision)
        if result is False:
            raise ConcurrencyError("The Text Master entry changed since it was loaded. Reload before saving.")
        if result is None:
            raise InvalidTextEntryError(f"Text Master entry not found: {master_text_id}")
        return result

    def export_excel(self, path):
        """Export all Text Master entries with their stable IDs."""
        return self.exchange.export_excel(path)

    def preview_excel_import(self, path):
        """Validate an Excel workbook without changing the Data Centre."""
        return self.exchange.preview_import(path)

    def commit_excel_import(self, preview, actor: str = "Excel Import"):
        """Atomically apply a previously reviewed import preview."""
        return self.exchange.commit_import(preview, actor)

    def statistics(self):
        """Return live dashboard counts from the Text Master store."""
        return self.repository.statistics()

    def recent_audit_events(self, limit: int = 100):
        """Return recent audited changes for the Data Centre history view."""
        return self.repository.recent_audit_events(limit)

    def audit_history(self, master_text_id: str):
        return self.repository.audit_history(master_text_id)
