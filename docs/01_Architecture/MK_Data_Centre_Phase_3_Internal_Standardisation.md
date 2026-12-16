# MK Data Centre — Phase 3: Internal Standardisation Workspace

## Purpose

Prepare and govern IP Saral's internal terminology standards before importing terminology from the PDM repository. This phase is an internal authoring and approval workspace only.

## Standard categories

- Property Name
- Option Name
- Option Value

These categories match the raw inventory fields available to the current Data Centre workflow.

## Lifecycle

1. Create a standard as Draft.
2. Edit Draft text and notes. Every edit increments the revision and is audited.
3. Review the definition and usage notes.
4. Explicitly approve the Draft. Approval is audited and increments the revision.
5. Archive obsolete standards without deleting their records or history.

Approved and Archived standards cannot be edited through the Draft editor. An archived standard is not silently reactivated.

## Duplicate and concurrency safeguards

- Comparison keys trim outer whitespace, collapse internal whitespace and compare case-insensitively.
- Duplicate standards are rejected within the same category.
- The same wording may exist in different categories.
- Draft updates require the revision originally loaded by the editor; stale updates are rejected.
- Excel imports validate the entire batch and commit atomically.
- Imported rows are always created as Drafts. Workbook IDs and status values are ignored.
- Import creates a SQLite backup before committing.

## Audit and traceability

Create, Draft update, approval and archive events are written to the shared audit event ledger with before/after snapshots where applicable. Each standard has a stable UUID and revision number. The workspace exposes per-standard history.

## Excel exchange

- Export includes stable Standard ID, category, standard text, status, notes, revision and audit metadata.
- Import requires Category and Standard Text; Notes are optional.
- Import creates new Draft records only. It does not update existing records, approve entries, archive entries or create source mappings.

## Phase boundary

This phase does not:
- Import or compare PDM terminology.
- Connect internal standards to raw inventory occurrences.
- Create, change or delete source mappings.
- Modify raw inventory records or source repositories.
- Export or update MDB data.

PDM reference extraction is Phase 4. Final approval and source mapping are Phase 5. MDB export/update is Phase 6.

## Database

Schema migration 7 adds revision, created_by and updated_by metadata to the existing standardisation master. Existing records are preserved; the Data Centre migration process creates a backup before applying the migration.
