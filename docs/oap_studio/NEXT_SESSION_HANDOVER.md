# MK OAP Studio — handover to the next session

**Written:** 2026-12-19. **M1 is COMMITTED: `6d78e970d6c0b582ab6e50b89f7a1ba7042d8870` — `feat(oap): implement OAP Studio foundation and M1 data model`** (33 files, 3566 insertions, 3 deletions; a second small docs commit may follow that only records this hash). **Next task: M2 (native OAP CSV generation). Do not start before reading this file.**
Create OAP licence and the investigation resources expire **30 Dec 2026**: any golden material still missing must be collected before then (section 6).

## 1. Completed phases

| Phase | Result | Where |
|---|---|---|
| Phase 1 investigation (clean-room, no decompilation) | done | `phase_1_investigation.md` |
| Golden collection | 21 base runs (the 16 documented examples plus variants) and 47 gap runs, 1340 input/output files; SHA-256 manifests verified consistent (0 missing, 0 mismatches) | local only, see section 6 |
| Spec verification | all **22** tables (incl. PropEdit2, PropEditProps, PropEditClasses) classified key / mandatory / optional against `oap_1.6-en.pdf`; observed-empty columns kept separate from spec-optional ones | `golden_reference_inventory.md` |
| Registration | `WorkbenchModule.OAP_STUDIO`, tile "04" repointed, placeholder page | section 5 |
| Test isolation (D of previous turn) | root cause: live-PDM workers from `ArticlesPage` leaking into the global thread pool; fixed in `tests/test_navigation_refresh.py` | section 7 |
| **M1** model + ID allocator | implemented, 152 tests | section 4 |

## 2. Final architecture decisions D1–D7

Authoritative text: `phase_2_model_and_id_allocator_proposal.md` section 8.

* **D1** illegal OAP-id characters: block, with a suggested replacement; never rewritten silently.
* **D2** commercial vs OFML ids: explicit user-maintained `AliasEntry` list; both sides kept verbatim; never inferred.
* **D3** same article in OCD and Metatype: blocking `OAP-SRC-OVERLAP` until `resolve_overlap(...)` records an owner.
* **D4** same article in several types: allowed when bindings do not collide (`OAP-KEY-DUP`, `OAP-VAR-MIX`, `OAP-VAR-NONE2` evaluated globally); INFO `OAP-VAR-MULTI-TYPE`.
* **D5** case-only differences: ERROR (`OAP-ID-CASE`, `OAP-KEY-CASE`).
* **D6** packages `models/oap_studio/`, `services/oap_studio/`, `tests/oap_studio/`.
* **D7** JSON project file only (schema 1, strict, atomic write).

## 3. Non-negotiable constraints (unchanged)

No decompiling or inspecting `.pyc/.pyd/.dll/.exe` of Create OAP; the installation is read-only; no licence bypass; no PDM connection; do not modify the OCD or Metatype services; golden and proprietary material stays outside git until redistribution rights are confirmed; no commit without presenting diff and tests; test caps 60 s / 120 s / 180 s.

## 4. Implemented classes and responsibilities

| File | Contents |
|---|---|
| `models/oap_studio/model.py` | `SourceKind`, `IdNamespace`, `VarCodeType`, `Severity`, `SourceStatus`; `OcdKey`, `MetatypeKey` (identity fields + traceability fields); `ArticleUid`, `uid_for`, `canonical_key`; `OapArticle` (frozen, validates source/key/uid agreement); `ArticleBinding`, `OapType`, `LanguageSettings`, `AliasEntry`, `OverlapResolution`, `Finding`; `OapProject` (aggregate: `add_article`, `add_type`, `bind`, `add_alias`, `resolve_overlap`, `articles_of`, `is_mixed`); `DuplicateArticleError` |
| `services/oap_studio/allocators.py` | `UidAllocator` (deterministic `ocd-`/`mt-` + 16 hex, `UidCollisionError`), `OapIdAllocator` (per-table, case-insensitive, prefix table `PREFIXES`, D1/D5 findings), `suggest_legal` |
| `services/oap_studio/validator.py` | `ProjectValidator.validate() -> ValidationReport` (findings only, never mutates); `source_status`, `source_findings` (STALE/MISSING against a source) |
| `services/oap_studio/sources.py` | `ArticleSource` protocol, `OcdArticleSource` (wraps `OcdCatalogueService` + `CatalogueScan`), `MetatypeArticleSource` (wraps `MetatypeArticleService.reconcile`), `SourceArticle`. Read-only; no PDM import |
| `services/oap_studio/store.py` | `to_dict`/`from_dict`/`save`/`load`, `ProjectFormatError` |
| `tests/oap_studio/` | `helpers.py`, `test_model_basic.py`, `test_allocators.py`, `test_validator.py`, `test_store.py`, `test_sources.py`, `test_golden_variants.py` |
| Registration | `core/modules.py` (enum + `ModuleItem`), `ui/pages/module_home_page.py` (tile 04 -> OAP Studio), tests `test_oap_studio_module_registration.py`, `test_oap_studio_integration.py`; `ui/main_window.py` untouched (placeholder routing already existed) |
| Tooling | `tools/oap_investigation/` (`run_golden_case.py`, `make_gap_cases.py`, `build_gap_manifest.py`, `inventory.py`, `spec_columns.py`, `column_report.py`) |

Known limits of M1: fingerprints cover identity and label only (no property/value facts); `MetatypeArticleSource` cannot enumerate covered OCD articles (reports `OAP-SRC-COVER-UNKNOWN`); `MetatypeKey.metatype_id` holds the article identifier of the Metatype article identity, to be revisited if M2 needs the real metatype id from `go_types`; the Metatype adapter calls `reconcile`, which stores its result in the in-memory workflow session (no disk write); no UI beyond the placeholder.

## 5. Registration status

`OAP_STUDIO` is a top-level module; tile 04 keeps position/geometry/styling; navigation OAP Studio <-> home <-> other modules is covered by tests; no duplicate registration. `WorkbenchModule.OAP` is no longer reachable from the home screen (its registry entries remain). **Open:** check the tile title "MK OAP Studio" fits on a real display (offscreen rendering has no fonts).

## 6. Golden reference status

Local only: `C:\OAP_Investigation\golden\` (`cases/`, `out/`, `MANIFEST.json`, `MANIFEST_GAPS.json`; not in git). Metadata-only inventories in `docs/oap_studio/_local/` are untracked and should stay unstaged.
Covered: all 22 tables, variant codes (None/Expr/PVC), `add_articles_by_oam`, position expressions, multilingual output (4 modes), collisions and 21 negative cases (N01–N21).
**Not covered (collect before 30 Dec if possible):** `ExtMediaType.PIM`, `SelectObj` actions, attach areas, `ActionChoice` view-type variants beyond the 5 choicelist examples, a real ebase build (`ebmkdb.exe`, optional adapter, never bundled).
Observed Create OAP laxness (accepts case-only names, illegal characters, same article in two types, PropEdit not last, future required version) is documented in inventory section 4; our validator is deliberately stricter.

## 7. Test results (2026-12-19)

New, passing: `tests/oap_studio` 152; registration + integration 11.
Combined with modules, navigation, home page: 199 passed.

Existing suites, same as baseline (not caused by OAP work):

| Suite | Result |
|---|---|
| OCD engine + `test_ocd_*` + `test_odb_identity_from_ocd` | 361 passed, 2 failed (`test_ocd_generator::test_generation_outcome_tracks_selected_and_truncated_articles`, `test_odb_identity_from_ocd::...name_proposal_is_separate_and_flagged_unverified`) |
| Metatype (`test_metatype*.py`) | 425 passed, 6 skipped (109 s, close to the group cap) |
| MDB export | 175 passed, 15 skipped |
| `test_article_obx*` | 169 passed, 2 failed (`test_article_obx_property_selection` x2) |
| `test_pricing_export_workflow`, `test_product_export_ui` | 7 + 1 failed (baseline) |
| `test_phase3_database_and_workspaces`, `test_independence`, `test_export_button_signal_args` | passed |
| `test_xocd_*` | 91 passed, **4 teardown errors** in `test_xocd_stale_publish_flow.py` (live-PDM worker `ui/pages/product_page.py` connecting at teardown; the previous session counted 2; count varies with the PDM timeout; file does not import any OAP code) |

**Tracked separately (user's uncommitted `articles_page` WIP, deliberately not touched):** `tests/test_maintenance_snapshot_consistency.py` — 6 failed, 47 passed, deterministic.
Not run: full suite (over the cap), application restart.
Suggestion (not done): a repo-wide `tests/conftest.py` that makes `PDMRepository.get_connection` raise would remove the live-PDM race everywhere.

## 8. Git state (final)

M1 is committed as `6d78e970` (message above, with the `Co-Authored-By: Claude Sonnet 5.5` line). Committed: the five registration/test files (`core/modules.py`, `ui/pages/module_home_page.py`, `tests/test_modules.py`, `tests/test_module_home_page.py`, `tests/test_navigation_refresh.py`), `models/oap_studio/`, `services/oap_studio/`, `tests/oap_studio/`, `tests/test_oap_studio_*.py`, `docs/oap_studio/` (only `_local/.gitignore` from `_local`), `tools/oap_investigation/`. Staged by explicit path; no golden data, binaries, `.pyc`, csv or json inventories are in the commit.
Re-verified before the commit: `tests/oap_studio` + registration + integration + modules + navigation + home page = **199 passed** (152 of them M1).

**Unrelated user work-in-progress, still uncommitted and untouched** (stage by explicit path only, never `git add -A`): modified `services/price_update_service.py`, `services/xocd_export_service.py`, `services/xocd_svn_service.py`, `tests/test_article_relation_binding.py`, `tests/test_background_exports.py`, `tests/test_maintenance_snapshot_consistency.py`, `ui/main_window.py`, `ui/pages/articles_page.py`; untracked `docs/03_Workflows/XOCD_Export_Parity.md`, `tests/test_xocd_*.py` (6 files), `tests/test_articles_base_length_selection.py`. Do not mix these into OAP commits. Attribution for future commits: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

**Outstanding technical gaps:** golden items not collected (PIM, SelectObj, attach areas, extra ActionChoice view types, real ebase build; licence ends 30 Dec 2026); M1 fingerprints identity+label only; Metatype coverage unknown; `MetatypeKey.metatype_id` semantics to be confirmed; no UI beyond the placeholder; tile title fit unchecked on a real display; full suite and app restart not run.

## 8a. Rules the next session must preserve

Clean-room (no decompiling, installation read-only, no licence bypass); no PDM connection and no import of `pdm_*`/`pyodbc`/writers in OAP code (enforced by `tests/oap_studio/test_sources.py`); OCD and Metatype services unmodified; source identity never merged; D1–D7 as in section 2; validator returns findings only; generation refuses when `ValidationReport.can_generate` is False; golden data stays in `C:\OAP_Investigation\golden\` (not in git, tests must skip when `OAP_GOLDEN_DIR` is unset); reuse M1 classes — do not duplicate models, allocators, adapters or validator.

## 9. Exact next task: M2 — native OAP CSV generation (defined, NOT started)

Scope: independent native generation of all 22 OAP 1.6 tables from an `OapProject`, then comparison with the golden references. **First task for the new session:** read this file, `golden_reference_inventory.md` and `phase_2_data_model_and_golden_strategy.md`, run `python -m pytest tests/oap_studio -q` (expect 152 passed), then create `services/oap_studio/oap_tables/` with the shared CSV writer (CRLF, `;`, quoting, NFC) and the first writer, `oap_type.csv`/`oap_article2type.csv`/`oap_metatype2type.csv`, tested against golden case `01_using_articles` and `02_using_metatypes`.

1. Create `services/oap_studio/oap_tables/` with one writer per table (start with the 7-table core: Type, Article2Type, Metatype2Type, NumTripel, Text, Image, Languages; then interactors/actions; PropEdit trio last).
2. Formatting rules from inventory sections 2–4: CRLF, `;` delimiter, CSV-quoting of `;` and `"`, NFC, ordering and banners as in the golden outputs, trailing-space padding of text ids as presentation only, `oap.inp_descr` generation.
3. Introduce the method-call id encoding (`MC_<basename>_<method>[_<args>]`) with golden-pinned tests (deferred from M1).
4. Add `ArticleSource.properties()` and `oam_class_articles()`; extend fingerprints; implement `OAP-PROP-PARTIAL`.
5. Golden comparison tests: level L0 (byte-identical for the 21 base cases where the tool was correct) and L1 (semantic) per `phase_2_data_model_and_golden_strategy.md`; the tests must skip cleanly when `OAP_GOLDEN_DIR` is not set (golden data is not in git).
6. Keep the ID rules of M1; the writer consumes `OapProject` + `ValidationReport.can_generate`, and refuses to write when blocked.
Exit: golden L0/L1 green for the covered cases; no PDM import; M1 tests still green.
