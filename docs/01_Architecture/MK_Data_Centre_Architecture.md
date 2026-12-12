# MK Data Centre — Architecture and Implementation Guardrails

**Status:** Approved architecture; phased implementation in progress on `main`  
**Scope:** MK Product Workbench  
**Initial domain:** Text Master  
**Development branch:** `main` (the earlier `feature/mk-data-centre-foundation` branch was merged and retired)

## 1. Purpose

MK Data Centre is the Workbench's persistent, reusable data-management platform. It is not a Text Workflow feature and must not be coupled to an active product Snapshot or a single product series.

Text Master is the first domain hosted by the Data Centre. Future domains may include Property Master, Product Master, Relations Master, Value/Option Master, translation resources, and other reusable reference datasets.

## 2. Architectural boundaries

- Data Centre owns its own persistent storage and lifecycle.
- It must remain available independently of whether a product project or Snapshot is open.
- It must not write to, mutate, or become embedded in the active Snapshot.
- Domain-specific records belong in domain-specific tables and services; do not create one generic catch-all data table.
- Shared infrastructure may provide database connection/lifecycle, schema migrations, IDs, audit events, import/export primitives, refresh-run tracking, validation, and analytics queries.
- Existing project persistence, MDB export, PDM access, and workflow behaviour remain unchanged.
- Data Centre must not automatically modify source series or MDB data.

## 3. Initial Text Master domain

English is the canonical source language. Translation work starts only after English terminology is reviewed and approved.

The first Text Master categories are:

1. Property Name
2. Property Value
3. Option Name
4. Option Value

Each approved master entry receives a stable, immutable Master Text ID. Store the category, canonical English text, normalised comparison key, status, timestamps, and audit history. Series/source occurrences are represented separately as mappings, so one master entry can be referenced by many series without losing provenance.

Exact-match auto-fill must use the appropriate category and exact English text after safe normalisation (at minimum trim surrounding whitespace; do not silently rewrite punctuation, case, units, or wording). Similar wording is a suggestion only and requires human approval. Do not merge entries merely because their text looks similar.

Translations, when introduced, are associated with the stable Master Text ID and language code, not copied as independent per-series master records. A change to approved English must flag existing translations for review; it must not silently overwrite them. Editing approved English also returns the entry to Draft until the revised canonical text is approved again.

## 4. Scan, compare, stage, apply

Text Workflow receives one lightweight **Scan & Compare with Text Master** action.

The operation is deliberately staged:

1. Read the selected/current series data without modifying it.
2. Extract English text and classify each occurrence into one of the four categories.
3. Compare against approved Text Master entries.
4. Produce a persistent or recoverable staging work table with source provenance and proposed action.
5. Classify results as exact match, new candidate, possible standardisation match, or conflict.
6. Auto-fill exact matches in the workflow view, clearly visually distinguished as master-sourced.
7. Require explicit user approval before adding new master entries, mapping ambiguous entries, or applying standardisation.
8. Apply only approved mappings to the current workflow/project through its existing supported save path.

A scan is read-only against source series and the active Snapshot. A scan must be repeatable and idempotent: repeating it must not create duplicate master entries or duplicate mappings.

## 5. Refresh and master-file exchange

The Data Centre provides controlled refresh operations:

- Full refresh: rescan the chosen scope.
- Incremental refresh: rescan new or changed sources where reliable change detection exists.
- Excel import/export: review or maintain data outside the application, then validate and import through a preview/staging step.

Refresh must never delete an approved master entry just because it is absent from the latest scan. It must retain history, record source/scope and timestamp, report additions/changes/conflicts, and require explicit approval for master changes. Imported files must be validated for category, stable ID, duplicate IDs, and conflicting values before any commit.

## 6. Data Centre UI

A separate Data Centre module will provide:

- Overview dashboard and category distribution charts.
- Text Master tables, filters, search, and detail views.
- Refresh Centre and refresh history.
- Import/export centre.
- Change/audit history.
- Future domain navigation.

Charts must be derived from actual stored data; never display placeholder statistics as real metrics.

Text Workflow itself remains lightweight: one scan/compare entry point and a reviewable work table. It does not become the administration UI for the entire Data Centre.

## 7. Persistence and safety

Use a dedicated, versioned persistence store separate from project/Snapshot files. Prefer the Python standard-library SQLite capability for the first local desktop implementation unless repository/runtime constraints discovered during implementation justify another existing supported store. Do not add a new database dependency without a demonstrated need.

The store must support:
- Explicit schema version and forward migrations.
- Transactions for imports, refresh commits, and apply operations.
- Foreign-key integrity and uniqueness constraints.
- Stable IDs that survive refresh and Excel round-trips.
- Audit trail for create/update/approve/archive actions.
- Backup before schema migration or bulk import.
- Graceful handling of missing, locked, or corrupt stores without damaging project data.

Do not store credentials or secrets in the Data Centre.

## 8. Non-goals for the first increment

- No automatic replacement of source text in series.
- No fuzzy auto-merging.
- No automatic translation generation.
- No changes to MDB export semantics.
- No changes to existing Text Workflow editing/save behaviour until a separately tested integration step.
- No broad refactor of ApplicationContext, project persistence, Snapshot, navigation, or existing services.

## 9. Safe implementation sequence

1. **Foundation (isolated):** persistence package, schema/migrations, repository/service layer, unit tests; no existing workflow integration.
2. **Text Master administration:** dedicated module UI, data table, filters, dashboard based on real database queries.
3. **Initial scan/import:** read-only extraction from selected series, staging, provenance, and controlled approval.
4. **Text Workflow integration:** add the single Scan & Compare action and staged results, preserving existing behaviour when the feature is unused.
5. **Exact-match auto-fill:** category-aware, English-only, visually distinguishable, with explicit source/master traceability.
6. **Standardisation review:** suggestions only, approval required.
7. **Translations:** attach language values to approved Master Text IDs.

The Text Workflow's Scan & Compare adapter reads the active Snapshot's English text blocks and maps `property`, `propvalue`, `option`, and `optionvalue` type codes to the four Text Master categories. Other text types and non-English language values are excluded from that action.

The Data Centre Refresh Centre also supports multi-series ingestion directly from the configured OCD repository workspaces. It reuses the Article OBX Generator's `WorkspaceCatalogueService`, `OcdCatalogueService`, `OcdCsvLoader`, and descriptor-defined schemas. For each selected manufacturer/program/series, it joins article and property-class assignments to property/value definitions and then to `ocd_propertytext.csv` and `ocd_propvaluetext.csv`. Property classes are classified conservatively using explicit standard class suffixes or explicit Attribute/Option class-name tokens; when those are absent, the linked English `PropClassText` description is evaluated using the existing `MdbClassificationService` rules (`Features` → Attribute; `Option` and Finish/Finishes/Finishing → Option). Short Text, Long Text, Visual, and Miscellaneous classes are excluded. Unknown or conflicting classes remain Unclassified and are shown in the per-series coverage report; reviewers can save an audited Attribute, Option, or Excluded override scoped to manufacturer + program + class ID. Only referenced English text IDs are imported into the corresponding Property Name/Value or Option Name/Value category.

OCD source lineage retains manufacturer, program, series, article number, property class, property ID, and text ID for each referenced text record. Full and Incremental refreshes soft-deactivate mapped source occurrences that disappear from a successfully loaded selected-series scope, audit the change, and reactivate them if they return. If optional PropClassText descriptions are missing or incomplete, the scan can still apply standard class-ID rules but suppresses source-removal reconciliation to avoid false deletions. A changed set of article/class/property references is staged even when the English text itself is unchanged. Identical text remains category-aware and reuses one Draft or Approved master entry across source occurrences rather than creating duplicate master records. Large repository scans cache OCD tables per program, use bounded similarity prefilters, report comparison progress, and page staging review in batches of 500.

Each increment must be implemented and tested on its own feature branch. Run the existing full test suite and focused new tests before integration. Do not merge to the working branch or `main` without explicit user approval.

## 10. Acceptance criteria for the foundation

- Opening a project without opening Data Centre behaves exactly as before.
- Data Centre storage is independent of project/Snapshot lifecycle.
- Creating, reading, updating, and archiving a master entry is transactional and audited.
- Master IDs remain stable across refresh and export/import.
- Schema migration and backup tests pass.
- No existing workflow, project, Snapshot, MDB export, or PDM behaviour is changed by the foundation increment.
