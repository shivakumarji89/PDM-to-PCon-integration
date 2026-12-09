# MK Data Centre — Foundation Implementation

**Increment:** 1 — isolated persistence foundation  
**Status:** Foundation, Text Master workflows, and multi-series OCD repository scan UI implemented; verification pending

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
- Schema version 3 adds source-lineage JSON, active/inactive source-occurrence state, and audited manufacturer/program/class-specific OCD classification overrides. Existing databases are backed up before this migration.
- A read-only Snapshot adapter extracts only English Property Name, Property Value, Option Name, and Option Value text blocks.
- The active-Snapshot adapter remains available for the Text Workflow's single-series Scan & Compare action. The Data Centre's multi-series Refresh Centre now reads OCD repository CSVs directly and submits source records to the same shared Text Master scan service; it does not construct or replace Workbench Snapshots.
- Batch scanning preloads the master-entry and source-occurrence indexes once per run and caches repeated similarity comparisons, avoiding repeated SQLite connections/lookups for every source record across large multi-series selections.
- Multi-series scanning rejects duplicate `(source system, series ID)` inputs in the same batch to prevent accidental duplicate ingestion.
- The Refresh Centre discovers manufacturer/program/series scopes from the configured OCD repository workspaces using the Article OBX Generator's existing `WorkspaceCatalogueService` / `OcdCatalogueService` discovery logic. Each series is selected independently for a combined scan.
- Refresh history displays the scanned scope. Staging rows preserve and display the OCD article → property class → property → text ID references, in addition to manufacturer, program, series, source entity type, entity ID, and field.
- The series selector includes an explicit Refresh OCD Catalogue action that recreates the catalogue reader and rescans the configured repository workspaces.
- Multi-series scans expose both Full Refresh and Incremental Refresh modes; Full Refresh is the default, while Incremental Refresh uses the source-occurrence mapping/change-detection rules in the scan service.
- Selected series are loaded through a new read-only OCD source adapter that reuses `OcdCsvLoader`, descriptor-defined schemas, and the repository `db` directory discovery. No PDM connection or active Workbench Snapshot is involved.
- English property names and values are extracted by joining the selected series' `ocd_article` → `ocd_propertyclass` → `ocd_property` / `ocd_propertyvalue` records to `ocd_propertytext.csv` and `ocd_propvaluetext.csv`. Only referenced text IDs and English language variants are included; multi-line text is joined in line order. Source CSV files are read-only.
- OCD stores Attribute and Option definitions in the shared `ocd_property` / `ocd_propertyvalue` tables. The loader classifies the owning property class using explicit standard class suffixes and class-name tokens first, then linked English `PropClassText` descriptions. `Features` maps to Attribute; `Option` and finish/finishes/finishing classes map to Option, including manufacturer-specific finish class names. Short Text, Long Text, Visual, and Miscellaneous classes are excluded. Unknown or conflicting classes remain Unclassified and are not imported automatically. The per-series classification report shows discovered class counts by Attribute, Option, Excluded, and Unclassified. Reviewers can map an Unclassified class to Attribute, Option, or Excluded; overrides are scoped to manufacturer + program + class ID, audited, and applied to future OCD scans.
- The multi-series OCD loader reports progress during series loading and Text Master comparison, supports cancellation between series, validates required source CSVs, and refuses to create a partial refresh run if any selected series fails to load.
- Source lineage is stored as structured context on staging rows and mapped occurrences. OCD records retain the associated program, article number, property class, property ID, and text ID; multiple article references for a shared text ID are preserved.
- Full and Incremental OCD refreshes compare the complete loaded selected-series scope. Previously mapped occurrences no longer present are marked inactive (not deleted), audited, and excluded from active occurrence counts. If an occurrence returns, it is reactivated. Incomplete scans with input issues or missing/incomplete optional PropClassText descriptions do not mark existing occurrences as removed.
- A change to the article/class/property references for an otherwise unchanged text ID is detected during Incremental Refresh and staged for re-linking so the stored lineage stays current.
- Identical text remains category-aware and is not duplicated in Text Master. Exact approved wording is linked automatically; a single Create / Reuse Draft decision maps identical pending wording across the current run, and later runs can reuse an existing Draft.
- Large-repository handling caches descriptor-loaded OCD CSV tables across selected series, applies safe length/upper-bound filters before expensive similarity scoring, and pages Refresh Centre staging in batches of 500 rows. Review actions fetch the selected staging row directly rather than reloading the complete run.
- One explicit Create / Reuse Draft decision maps all identical pending category/text occurrences in the same refresh run to one Master Text ID across series. Later scans detect and offer an existing exact Draft for reuse; unchanged incremental Draft mappings are skipped.
- Scan classification supports exact approved match, new candidate, possible standardisation suggestion, and conflict; similarity is suggestion-only.
- Incremental scans skip unchanged approved or Draft source mappings while updating last-seen metadata; full scans re-stage the complete scope and preserve existing approved standardisation and Draft mappings.
- Incremental last-seen updates are committed in the same SQLite transaction as the refresh run and its staging rows, so a failed run save cannot leave partial scan metadata behind.
- A source occurrence linked to a Draft is treated as unchanged only while the Draft's English text still exactly matches the source wording; editing that Draft causes the next scan to stage a conflict for review.
- Review actions support exact mapping, explicit standardisation approval, Draft creation/reuse, conflict resolution by selecting an approved entry or creating/reusing an eligible Draft, and rejection. Exact approved matches are linked automatically after single- or multi-series scans; the manual exact-match action remains available for pending staging from older or interrupted runs. One explicit mapping decision is propagated to identical pending source text in the same refresh run. Bulk exact-match application validates all targets and maps the pending exact-match rows in one transaction; it does not silently resolve conflicts, which remain subject to the explicit conflict-resolution action. Source Snapshot data is never edited by scan or review.

## Deliberately not included

- The standalone administration window remains available from Tools, and the home status strip also provides a Data Centre dashboard shortcut.
- No coupling to the active Workbench project or Snapshot; the OCD repository loader reads configured repository files directly and does not create a PDM context.
- The Text Workflow action still scans the active Snapshot only; multi-series loading is launched from Data Centre > Refresh Centre.
- No MDB export or PDM changes.
- No translation generation, fuzzy matching, or automatic source replacement.
- The Text workflow has one additive Scan & Compare action; it reads the active Snapshot, automatically links exact approved matches in the separate Data Centre occurrence map, and displays an Exact match indicator with the Master Text ID in the workflow table. It does not change source text or other Snapshot values.
- Full scans preserve already-approved standardisation mappings; incremental scans skip unchanged, approved mappings and update their last-seen timestamps.
- No automatic replacement of source text in series or automatic translation generation.

## Verification

Run the focused tests with:

    pytest tests/test_data_centre_foundation.py tests/test_data_centre_ocd_source_loader.py -q

Then run the full existing suite:

    pytest -q

The focused and full test suites must be executed in the project environment before treating this increment as verified. UI smoke testing (open/close, filters, CRUD, audit before/after detail, Excel export/import, pre-import backup creation, validation failures, OCD repository discovery and explicit catalogue refresh, multi-series selection, Full/Incremental mode selection, refresh-scope/source-identity visibility, exact-match indicators and automatic linking, progress/cancellation, and active-Snapshot isolation) is also required. This implementation should remain on feature/mk-data-centre-foundation until separately reviewed and approved for integration.
