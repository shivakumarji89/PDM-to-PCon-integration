# Shared Full Export Framework (OCD / XOCD)

## Purpose

Provide one target-neutral orchestration boundary for full OCD MDB and XOCD CSV
exports while retaining each format's existing writer, schema rules, validation,
identity mapping, conflict policy, and transactional file behaviour.

## Protected boundary

**The tested incremental ProductStudio MDB export is out of scope.** Do not
refactor, replace, route through, or change the behaviour of
`WorkflowMdbExportService` or its specialist incremental workflow exporters as
part of this framework. In particular, preserve the current session mappings,
attached-production safeguards, overwrite approvals, workflow status, and
per-workflow conflict handling.

The legacy full-template OCD exporter is also distinct from the incremental
MDB session pipeline. It must continue refusing to overwrite an active
ProductStudio incremental MDB.

## Existing target boundaries

| Target | Existing writer | Existing behaviour to preserve |
|---|---|---|
| Direct OCD MDB | `OcdExportService.export` | Copies a category template, builds a complete MDB in a temporary file, validates row counts, and replaces the destination only after a successful build. |
| XOCD CSV | `XocdExportService.export_series` | Writes a name-keyed CSV package; performs per-series upsert; existing series require explicit force after review; stages and swaps the package together. |
| Incremental ProductStudio MDB | `WorkflowMdbExportService` plus specialist exporters | Selected-article workflow exports into one active MDB session. **Protected; not a target of this refactor.** |

## Shared contract introduced

`core/export_contracts.py` defines immutable target-neutral request, scope,
status, and outcome types. It does not import exporters, perform I/O, resolve
IDs, or alter existing export paths.

- `ExportTarget`: identifies direct OCD MDB or XOCD CSV.
- `ExportScope`: distinguishes full scope (`None`) from an explicit selected
  article set. An explicit empty set is rejected; it is never promoted to full
  export by accident.
- `ExportRequest`: carries destination, scope, and target-specific options.
- `ExportOutcome`: normalizes success / validation-required / failure while
  retaining target-specific details.

## Application integration

The full-export UI actions in `ui/main_window.py` now dispatch through
`ApplicationContext.shared_full_export_service`:

- Direct full MDB export creates an `OCD_MDB` request with the selected article
  scope and the user's explicit overwrite approval. Existing registry
  standardisation, export-snapshot preparation, price-relation preparation,
  per-base-article class standardisation, background execution, and completion
  messaging remain in the UI flow.
- XOCD publish creates an `XOCD_CSV` request with the validated Articles-page
  selection and `force=True` after the existing SVN cleanup/update sequence.
  The native XOCD result is retained for the existing publish file list, stale
  file handling, SVN add/delete/commit, and progress UI.
- Maintenance's ProductStudio incremental MDB export still exits through its
  existing incremental path before the full-export coordinator is considered.

The coordinator's native result remains available as
`ExportOutcome.details["native_result"]`; the UI uses it for the established
target-specific success reporting and publish continuation. A normalized
failure is raised through the existing background runner failure callback.

## Integration sequence

1. Add and test the target-neutral contract without changing existing writers.
2. Implement a dedicated full-export coordinator that dispatches only to
   `OcdExportService` or `XocdExportService`.
3. Adapt each writer's native result into `ExportOutcome` without changing
   writer internals or validation policy.
4. Route full OCD MDB and XOCD UI exports through the coordinator while
   preserving existing preparation and publish steps.
5. Run the targeted coordinator and UI export regression tests, plus existing
   OCD, XOCD, and incremental-export regressions, before considering any
   further integration. Local execution results must be recorded separately;
   a commit is not evidence that tests passed.

## Shared business rules

`services/export_foundation.py` holds the rules more than one exporter applies:
relation-binding and price-base validation, article-to-class membership, and
working-copy preparation. It changes no writer schema.

| Rule | Full MDB | XOCD | Incremental |
|---|---|---|---|
| Relation-binding validation | yes | yes | own relation planner |
| Stale price-base validation | yes | via `validate_plan` | pricing |
| Imported article-to-class links | yes | yes | property-scope rule |

## MDB working copy exports

**Full MDB** (Generate > Export Full MDB (Working Copy)) copies the source MDB
and applies only `rows(working copy) - rows(imported baseline)`, both built by
the Full MDB builder and compared by natural keys
(`services/working_copy_mdb_export.py`). No category template is used.

**XOCD** reads the working copy only and always exports all of it. MDB
structures without an engineering field are stored on the working copy at
import (`services/mdb_source_data.py`): series, code schemes, property groups,
classification, tax and rounding.

**Incremental changes** (MDB tab Export MDB, Build Full MDB, Generate >
Export Changes to MDB (Working Copy)) write the same delta into the opened MDB,
in place, restricted to one workflow's tables
(`services/incremental_working_copy_export.py`). The PDM incremental writers are
not involved and are unchanged.

- Incremental rows are inserted or updated, never deleted. Full MDB also deletes
  what the working copy removed, with dependent rows (`mdb_delete_integrity.py`);
  shared texts, relation objects and code schemes go only when unreferenced.
- Both: a column is updated only when the MDB still holds what the builder
  reproduces from the import (or this working copy wrote it earlier); anything
  else is kept and reported.
- Both: the body of an existing code scheme is never regenerated. Schemes needing
  a manual change are listed.
- Properties and values added since the import get a text block from their own
  name when none exists. Values without a code, or with a code already used, are
  reported as not exported.
- MDB-sourced identifiers are written as they stand (`Leg_Finish`), in Full MDB
  and XOCD. XOCD takes value text links from the source MDB.
- Imported MDB text blocks are never dropped by a Text refresh.
- A run is refused when records disappeared and others were added in the same
  table (a possible rename).
- Not covered: price tables (use Pricing export), ODB, OFML type / ODB columns
  of new articles, text links for new values that have no text block, and new
  package identity on a template (PDM Product export).

## Non-negotiable acceptance criteria

- Existing incremental export behaviour and tests remain unchanged.
- The shared coordinator never calls incremental MDB workflow exporters.
- An explicit empty article selection fails safely.
- XOCD existing-series review/force semantics remain owned by XOCD.
- OCD template overwrite and active incremental MDB protection remain owned by
  OCD.
- No target-specific table/CSV schema is moved into the shared layer.
- No export is reported successful before the target writer reports success.
