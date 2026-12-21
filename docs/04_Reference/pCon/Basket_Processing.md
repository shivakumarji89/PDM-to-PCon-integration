# Basket Processing (three-worker batch processing)

Code: `services/basket_validation/{processing,register,executors,obx_records}.py`, UI `ui/dialogs/basket_processing_dialog.py`
(button *Basket Processing* on the Article OBX Generator page). Tests: `tests/test_basket_processing.py`.

## Verified contract of the external automation (`C:\pcon_automation\step18_batch_obx.py`, read 2026-12-20)
| Topic | Verified fact |
|---|---|
| Command | `python step18_batch_obx.py <source_dir> MM/DD/YYYY [--run-root DIR] [--inventory-only] [--only ...]`. No profile/session argument. |
| Input | Every `*.obx` under `<source_dir>` (recursive), one disposable quote + one headless session per file. Needs `C:\pcon_automation\manifest\manifest.json`. |
| Browser profile | Hard-coded `C:\pcon_automation\chrome_profile` (`launch_persistent_context`). **Two runs cannot be isolated => concurrency stays 1.** |
| Output | `<run-root>\batch_exports\<stem>_updated.obx`; `export_file` is that path as an absolute string. Report: `<run-root>\step18_batch_report.json` (rewritten after each file). |
| Checks | 11 keys; the real key is `checkboxes_unchecked_verified` (the Workbench label table had it reversed - fixed). |
| Errors | Per-file: status `FAIL` / `NOT VERIFIED`, text in `status_reason` and `errors`. Not logged in: batch abort, report **without** the file, exit code 0. Exit code is 0 even when every file fails. |
| Partial results | A file whose update popup reports fewer updates still gets exported (`FAIL`, `export_valid` true) - the Workbench decides per article from `updateState`. |
| `updateState` | step18 only *records* the export's `updateState` counts (`export_verification`); it never checks for `UpToDate`. The Workbench verifies it. |

## Real pCon data (files on the author's machine)
* `fff.obx` (1414 generated articles, all `Migratable`) vs pCon-updated `Project_191226-*.obx` of the same population:
  `basketId` unique and returned unchanged for 1414/1414; `ofmlvarcode` returned unchanged but only **1272 distinct** values (so it is not always an
  identity); the `final` number was rewritten by pCon for ~1060 articles; `itemType` changed `BasketAggregate -> BasketArticle` for 354 articles.
* Statuses seen: `Migratable`, `Unknown`, `Updatable`, `UpToDate`.
* Identity rule implemented: use, strongest first, each of ofmlvarcode / varcode / basketId that is present **and unique** across the source;
  `final`/base only as a flagged weak last resort. Matching accepts a record only if all its matching identity fields agree.
* The one documented non-retryable condition: pCon's "Article migration required" popup (step18 cannot answer it). A multi-article batch is bisected;
  a single-article batch that still shows it is permanent. Nothing else is classified permanent.

## Live findings (2026-12-20, real step18, real pCon.basket, quotes never saved)
1. Sources whose articles are not `UpToDate` (generated `Migratable`, exported `Updatable`) **cannot be processed by step18**: pCon's grid shows the
   *base* number for them while step18 checks the import against each article's *final* number and stops at `verify_import`, before Update.
   Every historic step18 PASS used already-`UpToDate` files (price-date refresh).
2. Staging `final = base` gets past that check, but pCon then answered `Articles updated: 0 / Articles invalid: 2` plus "An unexpected error has
   occurred" and crashed the page (2 articles). Not a usable work-around.
3. Hard-killing the Workbench orphaned step18 + headless Chrome (still holding the profile); cancel used `proc.terminate()`, which on Windows only ends the
   venv launcher. Cancel now kills the process tree.
4. After 3 consecutive batches failing identically with nothing verified, the job stops as *blocked* (resumable) instead of spending a real session per retry.

## Required external change before a real run can succeed
step18 (or a successor such as step23, which also needs a `--run-root` and a non-interactive migration policy) must accept articles that are not yet
`UpToDate`: verify the imported grid against the base number (or skip the number check) for such rows and tolerate `final` changing in the export.
Parallel sessions additionally need a per-run profile directory argument; until both exist, `AutomationExecutor.supports_session_isolation` stays `False`.
