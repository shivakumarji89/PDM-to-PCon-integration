"""SQLite lifecycle, schema migrations, transactions, and migration backups."""
from __future__ import annotations
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 10

def default_data_centre_path() -> Path:
    """Return a per-user data path, deliberately outside the project workspace."""
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        base = Path(root) if root else Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "MK Product Workbench" / "Data Centre" / "mk_data_centre.sqlite3"

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """CREATE TABLE text_master_entries (
            master_text_id TEXT PRIMARY KEY,
            category TEXT NOT NULL CHECK (category IN ('property_name', 'property_value', 'option_name', 'option_value')),
            english_text TEXT NOT NULL CHECK (length(trim(english_text)) > 0),
            comparison_key TEXT NOT NULL CHECK (length(comparison_key) > 0),
            status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'archived')),
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            created_by TEXT NOT NULL, updated_by TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
            UNIQUE (category, comparison_key)
        )""",
        """CREATE TABLE text_source_occurrences (
            source_occurrence_id TEXT PRIMARY KEY,
            master_text_id TEXT NOT NULL REFERENCES text_master_entries(master_text_id) ON DELETE RESTRICT,
            source_system TEXT NOT NULL, manufacturer TEXT NOT NULL DEFAULT '',
            series_id TEXT NOT NULL, series_name TEXT NOT NULL DEFAULT '',
            source_entity_type TEXT NOT NULL, source_entity_id TEXT NOT NULL,
            source_field TEXT NOT NULL, source_text TEXT NOT NULL,
            first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
            UNIQUE (source_system, series_id, source_entity_type, source_entity_id, source_field)
        )""",
        "CREATE INDEX idx_text_master_category_status ON text_master_entries(category, status)",
        "CREATE INDEX idx_text_master_comparison ON text_master_entries(category, comparison_key)",
        "CREATE INDEX idx_text_occurrences_master ON text_source_occurrences(master_text_id)",
        """CREATE TABLE audit_events (
            event_id TEXT PRIMARY KEY, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
            action TEXT NOT NULL, before_json TEXT, after_json TEXT,
            actor TEXT NOT NULL, created_at TEXT NOT NULL
        )""",
        "CREATE INDEX idx_audit_entity ON audit_events(entity_type, entity_id, created_at)",
        """CREATE TABLE refresh_runs (
            refresh_run_id TEXT PRIMARY KEY, domain TEXT NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('full', 'incremental', 'import')),
            scope_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('planned', 'running', 'completed', 'failed', 'cancelled')),
            started_at TEXT NOT NULL, completed_at TEXT, summary_json TEXT
        )""",
    ),
    2: (
        """CREATE TABLE text_scan_staging (
            staging_id TEXT PRIMARY KEY,
            refresh_run_id TEXT NOT NULL REFERENCES refresh_runs(refresh_run_id) ON DELETE CASCADE,
            source_occurrence_key TEXT NOT NULL,
            source_system TEXT NOT NULL,
            manufacturer TEXT NOT NULL DEFAULT '',
            series_id TEXT NOT NULL,
            series_name TEXT NOT NULL DEFAULT '',
            source_entity_type TEXT NOT NULL,
            source_entity_id TEXT NOT NULL,
            source_field TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN ('property_name', 'property_value', 'option_name', 'option_value')),
            source_text TEXT NOT NULL,
            classification TEXT NOT NULL CHECK (classification IN ('exact_match', 'new_candidate', 'possible_standardisation', 'conflict')),
            matched_master_text_id TEXT REFERENCES text_master_entries(master_text_id) ON DELETE RESTRICT,
            suggestions_json TEXT NOT NULL DEFAULT '[]',
            review_status TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending', 'mapped', 'draft_created', 'rejected')),
            created_at TEXT NOT NULL,
            UNIQUE (refresh_run_id, source_occurrence_key)
        )""",
        "CREATE INDEX idx_text_scan_run_classification ON text_scan_staging(refresh_run_id, classification, review_status)",
        "CREATE INDEX idx_text_scan_occurrence ON text_scan_staging(source_occurrence_key)",
    ),
    3: (
        "ALTER TABLE text_source_occurrences ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))",
        "ALTER TABLE text_source_occurrences ADD COLUMN source_context_json TEXT NOT NULL DEFAULT '{}'",
        "ALTER TABLE text_scan_staging ADD COLUMN source_context_json TEXT NOT NULL DEFAULT '{}'",
        "CREATE INDEX idx_text_occurrences_scope_active ON text_source_occurrences(source_system, series_id, is_active)",
        """CREATE TABLE ocd_classification_overrides (
            override_id TEXT PRIMARY KEY,
            manufacturer TEXT NOT NULL,
            program TEXT NOT NULL,
            class_id TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN ('Attribute', 'Option', 'Excluded')),
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            updated_by TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
            UNIQUE (manufacturer, program, class_id)
        )""",
        "CREATE INDEX idx_ocd_classification_scope ON ocd_classification_overrides(manufacturer, program)",
    ),
    4: (
        # Scan-time ledger of every source record seen, independent of whether a
        # reviewer has mapped it to Text Master yet. text_source_occurrences stays
        # the mapping table; this table is what makes incremental scans idempotent
        # and lets removals of not-yet-mapped text be detected.
        """CREATE TABLE text_source_observations (
            source_occurrence_key TEXT PRIMARY KEY,
            source_system TEXT NOT NULL, manufacturer TEXT NOT NULL DEFAULT '',
            series_id TEXT NOT NULL, series_name TEXT NOT NULL DEFAULT '',
            source_entity_type TEXT NOT NULL, source_entity_id TEXT NOT NULL,
            source_field TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN ('property_name', 'property_value', 'option_name', 'option_value')),
            source_text TEXT NOT NULL,
            source_context_json TEXT NOT NULL DEFAULT '{}',
            is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
            first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, last_changed_at TEXT NOT NULL,
            last_refresh_run_id TEXT
        )""",
        "CREATE INDEX idx_text_observations_scope ON text_source_observations(source_system, series_id, is_active)",
    ),
    5: (
        """CREATE TABLE raw_option_value_inventory (
            source_key TEXT PRIMARY KEY,
            source_system TEXT NOT NULL,
            manufacturer TEXT NOT NULL DEFAULT '',
            program TEXT NOT NULL DEFAULT '',
            series_id TEXT NOT NULL,
            series_name TEXT NOT NULL DEFAULT '',
            article_nr TEXT NOT NULL DEFAULT '',
            property_class_id TEXT NOT NULL DEFAULT '',
            property_id TEXT NOT NULL DEFAULT '',
            property_text_id TEXT NOT NULL DEFAULT '',
            property_name TEXT NOT NULL DEFAULT '',
            option_id TEXT NOT NULL DEFAULT '',
            option_text_id TEXT NOT NULL DEFAULT '',
            option_name TEXT NOT NULL DEFAULT '',
            option_value_id TEXT NOT NULL DEFAULT '',
            option_value_text_id TEXT NOT NULL DEFAULT '',
            option_value TEXT NOT NULL DEFAULT '',
            source_path TEXT NOT NULL DEFAULT '',
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
        )""",
        "CREATE INDEX idx_raw_inventory_scope ON raw_option_value_inventory(source_system, manufacturer, program, series_id, is_active)",
        "CREATE INDEX idx_raw_inventory_article ON raw_option_value_inventory(series_id, article_nr)",
        "CREATE INDEX idx_raw_inventory_property ON raw_option_value_inventory(property_id, option_id, option_value_id)",
        "CREATE INDEX idx_raw_inventory_text ON raw_option_value_inventory(option_name, option_value)",
    ),
    6: (
        """CREATE TABLE standardisation_master (
            standard_id TEXT PRIMARY KEY,
            category TEXT NOT NULL CHECK (category IN ('property_name', 'option_name', 'option_value')),
            standard_text TEXT NOT NULL CHECK (length(trim(standard_text)) > 0),
            comparison_key TEXT NOT NULL CHECK (length(comparison_key) > 0),
            status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'archived')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT,
            UNIQUE(category, comparison_key)
        )""",
        "CREATE INDEX idx_standardisation_master_category_status ON standardisation_master(category, status)",
        """CREATE TABLE raw_source_standard_mappings (
            source_key TEXT PRIMARY KEY REFERENCES raw_option_value_inventory(source_key) ON DELETE RESTRICT,
            standard_id TEXT NOT NULL REFERENCES standardisation_master(standard_id) ON DELETE RESTRICT,
            mapped_at TEXT NOT NULL,
            mapped_by TEXT NOT NULL DEFAULT 'user'
        )""",
        "CREATE INDEX idx_raw_standard_mappings_master ON raw_source_standard_mappings(standard_id)",
    ),
    7: (
        "ALTER TABLE standardisation_master ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)",
        "ALTER TABLE standardisation_master ADD COLUMN created_by TEXT NOT NULL DEFAULT 'Workbench User'",
        "ALTER TABLE standardisation_master ADD COLUMN updated_by TEXT NOT NULL DEFAULT 'Workbench User'",
    ),
    8: (
        """CREATE TABLE pdm_reference_observations (
            reference_key TEXT PRIMARY KEY,
            source_system TEXT NOT NULL DEFAULT 'PDM',
            manufacturer TEXT NOT NULL DEFAULT '',
            program TEXT NOT NULL DEFAULT '',
            series_id TEXT NOT NULL,
            series_name TEXT NOT NULL DEFAULT '',
            article_nr TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL CHECK (category IN ('property_name', 'option_name', 'option_value')),
            source_text TEXT NOT NULL CHECK (length(trim(source_text)) > 0),
            source_entity_type TEXT NOT NULL,
            source_entity_id TEXT NOT NULL,
            source_field TEXT NOT NULL,
            source_context_json TEXT NOT NULL DEFAULT '{}',
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
        )""",
        "CREATE INDEX idx_pdm_reference_scope ON pdm_reference_observations(manufacturer, program, series_id, is_active)",
        "CREATE INDEX idx_pdm_reference_text ON pdm_reference_observations(category, source_text)",
    ),
    9: (
        """CREATE TABLE standardisation_mapping_history (
            mapping_event_id TEXT PRIMARY KEY,
            source_key TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('mapped', 'unmapped')),
            before_standard_id TEXT,
            after_standard_id TEXT,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX idx_standard_mapping_history_source ON standardisation_mapping_history(source_key, created_at)",
    ),
    10: (
        "ALTER TABLE standardisation_mapping_history ADD COLUMN category TEXT NOT NULL DEFAULT 'option_value'",
        "UPDATE standardisation_mapping_history SET category = COALESCE((SELECT category FROM standardisation_master WHERE standard_id=COALESCE(after_standard_id, before_standard_id)), 'option_value')",
        "ALTER TABLE raw_source_standard_mappings RENAME TO raw_source_standard_mappings_legacy",
        """CREATE TABLE raw_source_standard_mappings (
            source_key TEXT NOT NULL REFERENCES raw_option_value_inventory(source_key) ON DELETE RESTRICT,
            category TEXT NOT NULL CHECK (category IN ('property_name', 'option_name', 'option_value')),
            standard_id TEXT NOT NULL REFERENCES standardisation_master(standard_id) ON DELETE RESTRICT,
            mapped_at TEXT NOT NULL,
            mapped_by TEXT NOT NULL DEFAULT 'user',
            PRIMARY KEY (source_key, category)
        )""",
        """INSERT INTO raw_source_standard_mappings
            (source_key, category, standard_id, mapped_at, mapped_by)
            SELECT r.source_key, s.category, r.standard_id, r.mapped_at, r.mapped_by
            FROM raw_source_standard_mappings_legacy r
            JOIN standardisation_master s ON s.standard_id=r.standard_id""",
        "DROP TABLE raw_source_standard_mappings_legacy",
        "CREATE INDEX idx_raw_standard_mappings_master ON raw_source_standard_mappings(standard_id)",
    ),
}

class UnsupportedSchemaVersionError(RuntimeError):
    """Raised when a database was created by a newer application version."""

class DataCentreDatabase:
    """Owns a dedicated SQLite file; it never uses a project or Snapshot path."""
    def __init__(self, path: str | os.PathLike | None = None, timeout: float = 5.0):
        self.path = Path(path) if path is not None else default_data_centre_path()
        self.timeout = timeout

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {max(1, int(self.timeout * 1000))}")
        return connection

    def initialize(self) -> None:
        """Create the store and apply forward migrations, backing up before upgrades."""
        existed = self.path.is_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise UnsupportedSchemaVersionError(
                    f"Data Centre database schema {version} is newer than supported schema {SCHEMA_VERSION}."
                )
            if version == SCHEMA_VERSION:
                return
            if version < SCHEMA_VERSION and existed and self._has_user_tables(connection):
                self._create_backup(connection)
            connection.execute("BEGIN IMMEDIATE")
            try:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                if version > SCHEMA_VERSION:
                    raise UnsupportedSchemaVersionError(
                        f"Data Centre database schema {version} is newer than supported schema {SCHEMA_VERSION}."
                    )
                while version < SCHEMA_VERSION:
                    next_version = version + 1
                    for statement in _MIGRATIONS[next_version]:
                        connection.execute(statement)
                    connection.execute(f"PRAGMA user_version = {next_version}")
                    version = next_version
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        finally:
            connection.close()

    @staticmethod
    def _has_user_tables(connection: sqlite3.Connection) -> bool:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
        ).fetchone()
        return row is not None

    def _create_backup(self, source: sqlite3.Connection) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = self.path.with_name(f"{self.path.name}.pre-migration-{stamp}.bak")
        target = sqlite3.connect(backup_path)
        try:
            source.backup(target)
        finally:
            target.close()
        return backup_path

    def create_backup(self, reason: str = "backup") -> Path:
        """Create a consistent SQLite backup before a bulk data operation."""
        self.initialize()
        safe_reason = "".join(
            character for character in str(reason).lower()
            if character.isalnum() or character in "-_"
        ) or "backup"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = self.path.with_name(
            f"{self.path.name}.{safe_reason}-{stamp}.bak"
        )
        with self.read_connection() as source:
            target = sqlite3.connect(backup_path)
            try:
                source.backup(target)
            finally:
                target.close()
        return backup_path

    @contextmanager
    def transaction(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside an atomic transaction; rollback on any error."""
        self.initialize()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a short-lived read connection after ensuring the schema exists."""
        self.initialize()
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()
