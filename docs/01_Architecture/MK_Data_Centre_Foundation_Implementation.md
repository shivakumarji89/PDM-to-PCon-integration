# MK Data Centre — Foundation Implementation

**Increment:** 1 — isolated persistence foundation  
**Status:** Initial implementation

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

## Deliberately not included

- No UI or navigation changes.
- No ApplicationContext or project/Snapshot integration.
- No Text Workflow changes or source-series scanning.
- No MDB export or PDM changes.
- No translation generation, fuzzy matching, or automatic source replacement.

## Verification

Run the focused tests with:

    pytest tests/test_data_centre_foundation.py -q

Then run the full existing suite:

    pytest -q

The focused and full test suites must be executed in the project environment before treating this increment as verified. This implementation should remain on feature/mk-data-centre-foundation until separately reviewed and approved for integration.
