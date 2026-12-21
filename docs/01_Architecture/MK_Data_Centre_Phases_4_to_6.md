# MK Data Centre Phases 4–6

## Phase 4 — PDM Repository Reference

- Loads PDM ProductRange groups through a dedicated, isolated ApplicationContext.
- The Data Centre does not replace the Workbench's active Snapshot.
- Selected series are loaded as a complete batch. If any selected series fails or the load is cancelled, no PDM reference rows are committed.
- English Property, Option and OptionValue text blocks are stored in `pdm_reference_observations`, separate from OCD raw inventory and internal standards.
- The PDM Reference tab compares source wording to internal standards and reports exact approved, exact non-approved, or no exact match.
- No comparison action approves, edits, or maps an internal standard.
- Inactive reconciliation is intentionally deferred until PDM supplies a stable manufacturer/program/series identity tuple. A display name is not used as a deletion key.

## Phase 5 — Source Mapping

- The Source Mapping tab lists raw OCD occurrences by terminology category.
- Only approved standards of the same category can be selected.
- Mapping is explicit and atomic. A single raw occurrence can carry separate Property Name, Option Name and Option Value mappings. Missing source occurrences and conflicting existing mappings abort the entire selected batch.
- Raw source records and source text IDs are not modified.
- Unmapping removes only the current mapping; a separate mapping-history table retains map/unmap events.
- PDM reference observations are not included in OCD source mapping.

## Phase 6 — MDB Export / Update

- The user selects an existing OCD MDB file.
- Preview reads the actual target schema and requires `tCOMd_Text` and `com_Text_1_en`.
- Only mapped source text IDs are considered. Property Name, Option Name and Option Value mappings resolve through their respective source text-ID fields.
- IDs must be numeric and present in the target MDB. Missing or conflicting IDs block the whole preview; the exporter does not silently apply a partial batch.
- Preview identifies changed and already-current rows. The UI requires a separate confirmation before writing.
- A timestamped copy of the MDB is created before writing.
- Updates are limited to the English text column and execute as one MDB transaction. Other languages and relationship tables are not changed.
- Every updated ID is read back. A failed transaction or failed read-back restores the original MDB from the backup.
- Current implementation limits each export preview to 2,000 mapped occurrences. Narrow the category and repeat for additional batches.

## Safety boundaries

- Raw Inventory remains immutable.
- PDM Reference remains a separate read-only source layer.
- Internal standards are not automatically changed by PDM comparison.
- Mapping is not inferred from similar wording.
- MDB update is not attempted until mappings exist and the user confirms the preview.
