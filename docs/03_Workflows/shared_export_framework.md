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

## Integration sequence

1. Add and test the target-neutral contract without changing existing writers.
2. Implement a dedicated full-export coordinator that dispatches only to
   `OcdExportService` or `XocdExportService`.
3. Adapt each writer's native result into `ExportOutcome` without changing
   writer internals or validation policy.
4. Add coordinator-level tests for scope propagation, cancellation/failure,
   existing-series validation, destination protection, and target dispatch.
5. Run the existing OCD, XOCD, and incremental-export regression suites before
   considering any further integration.

## Non-negotiable acceptance criteria

- Existing incremental export behaviour and tests remain unchanged.
- The shared coordinator never calls incremental MDB workflow exporters.
- An explicit empty article selection fails safely.
- XOCD existing-series review/force semantics remain owned by XOCD.
- OCD template overwrite and active incremental MDB protection remain owned by
  OCD.
- No target-specific table/CSV schema is moved into the shared layer.
- No export is reported successful before the target writer reports success.
