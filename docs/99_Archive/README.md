# Archive

Historical, superseded, and temporary documentation. Nothing here should be treated as current truth — always follow the `SUPERSEDED BY` pointer at the top of each file to the canonical document.

| Folder | Contents |
|---|---|
| [Superseded/](./Superseded/) | Documents whose findings were merged into (and are now fully covered by) a canonical document elsewhere: the PDM reduction-engine investigation trio (merged into [`../02_Domain/PDM/Reduction_and_Family_Rules.md`](../02_Domain/PDM/Reduction_and_Family_Rules.md)), and the pre-HMX-evidence "MDF" export/import requirements report (encoding claims superseded by [`../02_Domain/Article_Encoding/Article_Encoding.md`](../02_Domain/Article_Encoding/Article_Encoding.md)) |
| [Historical/](./Historical/) | Full investigation evidence trails kept for reference, consolidated into a canonical document: the 8-file Metatype investigation (consolidated into [`../02_Domain/Engineering/Metatype.md`](../02_Domain/Engineering/Metatype.md)) |
| [Performance/](./Performance/) | Dated, commit-pinned performance measurement reports retained as historical records (not superseded; their numbers describe past code) |
| [Temporary/](./Temporary/) | Reserved for future temporary/AI-generated working notes that should not become authoritative documentation |

Every archived document that was merged carries a header of the form:

```
STATUS: ARCHIVED
SUPERSEDED BY: <canonical document>
```

Files in `Performance/` are historical records, not merged documents, so they carry no such header.

## Archive manifest

Files moved without content changes. `phase1_performance_baseline.md` and `phase2_performance.md` were verified byte-identical (SHA-256) to their last committed versions; `pdm_family_load_performance.md` has identical text but CRLF line endings in the working copy (committed version uses LF), so it was verified identical ignoring line endings.

| Original path | Archived path | Reason | Date | Status |
|---|---|---|---|---|
| `docs/03_Workflows/phase1_performance_baseline.md` | `docs/99_Archive/Performance/phase1_performance_baseline.md` | One-off Phase 1 baseline, pinned to commit `ea18115`; no inbound code, test, CI or README references | 2026-11-28 | Historical |
| `docs/03_Workflows/phase2_performance.md` | `docs/99_Archive/Performance/phase2_performance.md` | One-off Phase 2 measurements; only inbound/outbound link is to the Phase 1 report (same folder, still valid) | 2026-11-28 | Historical |
| `docs/03_Workflows/pdm_family_load_performance.md` | `docs/99_Archive/Performance/pdm_family_load_performance.md` | One-off live-PDM measurement pinned to commit `4f7e5de`; no inbound references | 2026-11-28 | Historical |

The scripts that produced these numbers (`tools/perf_phase1_baseline.py`, `tools/perf_phase2_baseline.py`, `scripts/validate_family_load.py`) were not moved and can still reproduce them.
