# MK Data Centre — Foundation Implementation

**Increment:** 1 — isolated persistence foundation  
**Status:** Foundation, Text Master workflows, and multi-series PDM scan UI implemented; verification pending

## Delivered scope

- Dedicated per-user SQLite database path outside the active project and Snapshot workspace.
- Versioned schema migration using SQLite's built-in user_version.
- Automatic SQLite backup before upgrading a pre-existing database that contains user tables.
- Shared infrastructure tables for audit events and refresh-run tracking.
- Domain-specific Text Master table and source-occurrence mapping table.
- Four initial categories: Property Name, Property Value, Option Name, and Option Value.
- Stable UUID identifiers, draft/approved/archived status, revision numbers, and audit history.
- Category-aware uniqueness and conservative exact comparison: only surrounding whitespace is trimmed.
- Exact lookup is restricted to approved entries and never performs fuzzy matching.
- Optimistic revision checks prevent stale edits from silently overwriting newer changes.
- Editing approved English text returns the entry to Draft so it must be approved again.
- A standalone Data Centre window is available from Tools; it does not depend on a project or Snapshot.
- Overview metrics and category bars are calculated from live database queries.
- Text Master administration supports search, category/status filters, create, edit, approve, archive, and audit history. Audit events expose before/after snapshots through the Audit History detail view.
- Excel export preserves Master Text IDs. Import provides a validation preview and a single atomic commit; new entries are Draft and imported status values cannot approve entries. A consistent SQLite backup is created before any import that will create or update entries, and the backup path is shown after success.
- Import validates IDs, categories, duplicate text, formulas, and changed/archived records; conflicts block the whole import.
- Schema version 2 adds persistent scan staging linked to refresh-run history.
- A read-only Snapshot adapter extracts only English Property Name, Property Value, Option Name, and Option Value text blocks.
- `scan_snapshots(...)` accepts multiple already-loaded product-series Snapshots and combines them into one refresh run against the same shared Text Master. The run records each series in its scope, and source occurrence identity retains series provenance.
- Batch scanning preloads the master-entry and source-occurrence indexes once per run and caches repeated similarity comparisons, avoiding repeated SQLite connections/lookups for every source record across large multi-series selections.
- Multi-series scanning rejects duplicate `(source system, series ID)` inputs in the same batch to prevent accidental duplicate ingestion.
- The Refresh Centre can load the configured PDM product catalogue, group products by stable ProductRange/series ID, and let the user select multiple series for one scan.
- Refresh history displays the scanned scope, and each staging row exposes the source entity type, entity ID, and field so reviewers can trace a candidate or conflict to its source occurrence.
- The series selector includes an explicit Refresh PDM Catalogue action that bypasses the local catalogue cache and refreshes it from the configured PDM source.
- Multi-series scans expose both Full Refresh and Incremental Refresh modes; Full Refresh is the default, while Incremental Refresh uses the source-occurrence mapping/change-detection rules in the scan service.
- Selected series are loaded through the existing PDM family loader in a separate `ApplicationContext`; the active Workbench Snapshot and project are not used or replaced.
- English text blocks are derived from each loaded series using the existing `EngineeringTextService`, then combined into one shared Text Master refresh run.
- The multi-series loader reports progress, supports cancellation between series, and refuses to create a partial refresh run if any selected series fails to load.
- One explicit Create / Reuse Draft decision maps all identical pending category/text occurrences in the same refresh run to one Master Text ID across series. Later scans detect and offer an existing exact Draft for reuse; unchanged incremental Draft mappings are skipped.
- Scan classification supports exact approved match, new candidate, possible standardisation suggestion, and conflict; similarity is suggestion-only.
- Incremental scans skip unchanged approved or Draft source mappings while updating last-seen metadata; full scans re-stage the complete scope and preserve existing approved standardisation and Draft mappings.
- Incremental last-seen updates are committed in the same SQLite transaction as the refresh run and its staging rows, so a failed run save cannot leave partial scan metadata behind.
- A source occurrence linked to a Draft is treated as unchanged only while the Draft's English text still exactly matches the source wording; editing that Draft causes the next scan to stage a conflict for review.
- Review actions support exact mapping, explicit standardisation approval, Draft creation/reuse, conflict resolution by selecting an approved entry or creating/reusing an eligible Draft, and rejection. Exact approved matches are linked automatically after single- or multi-series scans; the manual exact-match action remains available for pending staging from older or interrupted runs. One explicit mapping decision is propagated to identical pending source text in the same refresh run. Bulk exact-match application validates all targets and maps the pending exact-match rows in one transaction; it does not silently resolve conflicts, which remain subject to the explicit conflict-resolution action. Source Snapshot data is never edited by scan or review.

## Deliberately not included

- No changes to existing workflow navigation; the standalone administration window is opened from Tools.
- No coupling to the active Workbench ApplicationContext, project, or Snapshot; the PDM batch loader creates a separate short-lived context solely to read selected series.
- The Text Workflow action still scans the active Snapshot only; multi-series loading is launched from Data Centre > Refresh Centre.
- No MDB export or PDM changes.
- No translation generation, fuzzy matching, or automatic source replacement.
- The Text workflow has one additive Scan & Compare action; it reads the active Snapshot, automatically links exact approved matches in the separate Data Centre occurrence map, and displays an Exact match indicator with the Master Text ID in the workflow table. It does not change source text or other Snapshot values.
- Full scans preserve already-approved standardisation mappings; incremental scans skip unchanged, approved mappings and update their last-seen timestamps.
- No automatic replacement of source text in series or automatic translation generation.

## Verification

Run the focused tests with:

    pytest tests/test_data_centre_foundation.py -q

Then run the full existing suite:

    pytest -q

The focused and full test suites must be executed in the project environment before treating this increment as verified. UI smoke testing (open/close, filters, CRUD, audit before/after detail, Excel export/import, pre-import backup creation, validation failures, PDM catalogue loading and explicit cache refresh, multi-series selection, Full/Incremental mode selection, refresh-scope/source-identity visibility, exact-match indicators and automatic linking, progress/cancellation, and active-Snapshot isolation) is also required. This implementation should remain on feature/mk-data-centre-foundation until separately reviewed and approved for integration.
