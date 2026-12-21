# MK OAP Studio — Integration notes and live-test guide

Status: implemented, **uncommitted**, awaiting review. Nothing here has been live-tested by a user yet.

## 1. Architecture

```
ui/pages/oap_studio_page.py        OapStudioPage (BasePage) – header (Back to Modules only), 6 tabs, navigate()
ui/oap_studio/*                    one StudioTab per area; no business logic
services/oap_studio/session.py     StudioSession – Qt-free controller used by the UI and by tests
services/oap_studio/runtime.py     SourceHub – opens OCD / Metatype read-only from AppConfig
services/oap_studio/sources.py     ArticleSource adapters (OCD, Metatype), properties, OAM, fingerprints
services/oap_studio/properties.py  property analysis (OAP-PROP-*)
services/oap_studio/assets.py      image slots, PNG checks, import, delivery
services/oap_studio/studio_validation.py  merges every finding source into one report
services/oap_studio/generation.py  temp dir -> verify -> atomic finalize, generation_report.json/txt
services/oap_studio/studio_store.py / design_store.py   .oapstudio bundle (JSON, atomic save)
services/oap_studio/oap_tables/    M2 native 22-table CSV engine (independent of the UI)
```

* No new PDM connection, no change to OCD or Metatype processing, no Create OAP dependency, no pCon SDK, no Basket.
* OCD: `OcdCsvLoader` + `build_article_model` (read-only). Metatype: `MetatypeTableLoader.load_family` +
  `MetatypeArticleService.build` directly, so nothing is written to a workflow session.
* The only edit to existing Workbench files: `ui/main_window.py` (opens the page for the OAP Studio tile, lazy build,
  back to module home), plus small additive edits to M1 `allocators.py` (`restore`, `release`) and `validator.py`
  (full fingerprint comparison).

### Technical correction: Metatype id
The OAP metatype id is `go_articles.id` (e.g. `MT_LS_Desk`), **not** the article number. The M1 adapter keyed by article
number, which would have produced a wrong `Metatype2Type`. `MetatypeArticleSource` now keys by metatype id and records
the article numbers it covers; rows without an id are skipped and listed in `.skipped`.

### Property completeness
A property is complete when it has a name, a format and — unless its format is free input — at least one value.
Gaps are `no-name`, `no-format`, `no-values`. All `OAP-PROP-*` findings (`PARTIAL, UNKNOWN, INCOMPLETE, VALUE, SOURCE,
CLASS`) are **warnings**; they never block generation.

### OAM
`<program>/ANY/1/oam/oam_article2ofml.csv`; column 2 is matched against the OAM class. Ambiguous articles are reported
and excluded. The scope heuristic uses the program named like the OAP series.

## 2. Generation
Stages: validation → destination → tables → assets → write → verify → finalize. Output is built in
`.<name>.tmp-xxxx`, read back and compared, then renamed atomically. An existing package is only replaced after explicit
confirmation (old one kept as `.bak-xxxx` during the swap). A non-empty folder without `oap_version.csv` is never
overwritten. Output is deterministic. Errors are reported by table / article / property / field; warnings are separate.
Success is only reported after the completeness check (all 22 tables + images present).

## 3. Known limitations / blockers
* Nested method-call hash id is not reproducible from the spec; golden gaps: SelectObj, DeleteObj, PIM, Self.
* 3D directions limited to Front/Rear/Top.
* Images must be PNG (RGB/RGBA, 8-bit, non-interlaced). Conversion/resizing needs Pillow and is explicit. List-image size
  only warns. No placeholder images are ever fabricated; a missing image is a blocking error.
* Text names are OAP ids: no spaces or special characters (the UI says so in the field labels).
* Design elements can be added and deleted but not renamed; no undo.
* Full golden comparison needs `OAP_GOLDEN_DIR` (not in Git).
* Pre-existing baseline failures unrelated to this work: `test_ocd_generator`, `test_odb_identity_from_ocd`,
  `test_article_obx_property_selection` (2), pricing/product export UI tests, `test_maintenance_snapshot_consistency` (6),
  `test_xocd_stale_publish_flow` teardown errors.

## 4. Live-test guide
1. **Open** – start the Workbench (`python main.py`), choose the **OAP Studio** tile on the module home. *← Back to Modules* returns.
2. **Prepare** – make sure OCD workspace(s) (`manufacturer_workspaces` / `repository_workspaces`) and
   `metatype_repository_root` (default `…\_repository\hmx`) are configured in Settings.
3. **Working project** – a new empty project exists on entry (File ▸ *New* starts another). Use File ▸ *Save As…*
   (`.oapstudio`; assets go to `<name>.assets`) and File ▸ *Open…* to resume. OAP manufacturer/series are taken from the
   first articles you add; there is no Project tab.
4. **Select articles** – tab *Source articles*: open OCD and/or Metatype, filter manufacturer/series, add articles.
   Mixed projects are allowed; source identity is kept per article. Check *properties* and completeness shown there.
5. **Types** – tab *Type assignment*: add types, assign articles (and OAM classes); resolve overlaps; add aliases for
   each manufacturer/series (otherwise `OAP-ALIAS-MISSING`).
6. **Design** – tab *Design builder*: interactors, actions, choice lists, image sets, conditions.
7. **Assets** – tab *Assets*: import PNGs per slot and DPR (1 and 2).
8. **Validate** – tab *Validation*; double-click a finding to jump to the item. Errors block generation, warnings don't.
9. **Generate** – tab *Generation*: choose destination, confirm overwrite if asked, run. The package folder contains the
   22 CSV tables, `images/…`, `generation_report.json` and `.txt`.
10. **If something fails** – read `generation_report.json/.txt` (stage, table, article, property, field), keep the
    `.oapstudio` file; the temp folder is removed automatically and an existing package is untouched.

Tests: `python -m pytest tests/oap_studio -q` (offscreen Qt is set by the tests).

## 5. Repository integration (added before user acceptance testing)

```
core/config.py (AppConfig)  ->  services/oap_studio/repository.py   discovery + connection state (read-only)
core/repository_workspace   ->  check_location / connect_workspace    the same helpers the home page uses
WorkspaceCatalogueService   ->  SourceHub.open_ocd                    OCD programs / manufacturers (from data)
MetatypeTableLoader         ->  SourceHub.open_metatype               Metatype series, go_articles.id, covered nrs
services/oap_studio/links.py                                           OCD <-> Metatype relationships
```

* **Repositories** = `manufacturer_workspaces` + `repository_workspaces` (+ `metatype_repository_root` when no workspace
  contains it). Nothing is hardcoded; a state (`connected / missing / not_a_folder / no_permission / unreachable`) is
  shown per repository and an unreachable one never blocks the others. `SourceHub(config, context)` also keeps
  `context.repository_workspaces` in step with the home page.
* **Manufacturers**: OCD ids come from `ocd_article`; OFML ids from the `go_articles` tables (`hm` vs `hmx` stay separate
  namespaces). **Metatype roots** are found by layout (`<root>/<series>/<version>/go_articles.csv`), several are
  supported; a series present in two roots is routed by manufacturer or an explicit repository, never guessed.
* **Identity**: Metatype = `go_articles.id` with the covered article numbers; OCD = article number. One Metatype stays one
  record however many articles it covers.
* **Relationships** (`links.py`, read-only): Metatype covers (go_articles); OCD OFML class (OAM); *same article* only when
  manufacturer/series are identical or an explicit alias maps them, and the article number is identical (the
  `OAP-SRC-OVERLAP` rule). Without an alias the UI says "not established". Owning an overlap remains the user's choice.
* **UI** (tab 2): repository table, *Connect / refresh repositories* (auto-connects when the tab is first shown),
  Repository / Source / Manufacturer / Series filters, free-text search, *Covers* column, relationships panel.
  *Connect / refresh* rebuilds the adapters, so repository changes are picked up without restarting.
* **Persistence**: unchanged `.oapstudio` schema; the keys (manufacturer, series, id) plus fingerprint and covered numbers
  are enough to resolve every record again from the configured repositories (*Check against sources*).
* **Tests**: `test_repository_integration.py` (on-disk repositories), `test_repository_ui.py` (tab driven like a user),
  `test_repository_real_data.py` (configured HM/Knoll; skips, never fakes, when a repository is unreachable; run with `-s`).

### First manual acceptance test
1. `python main.py` → *OAP Studio* tile. 2. A working project is already open; the first tab is *1 Source articles*: the repository table fills (HM and Knoll: state *connected*). 4. Repository = HM, Source = OCD,
Manufacturer = HM, Series = AERON → *List articles* → select `AER1A11` (the relationships panel shows its OFML class and
"no alias") → *Add selected*. 5. Source = Metatype, Series = aeron → *List articles* → select `MT_Aeron` (identifier is
`go_articles.id`, *Covers* lists article numbers) → *Add selected*. 6. Tab *2 Types* → add alias HM/AERON ↔ hmx/aeron; back
in tab 1 select `MT_Aeron` in the project table: 32 OCD articles are listed as the same articles; the overlap with
`AER1A11` is now an `OAP-SRC-OVERLAP` error until you choose an owner in *Types*. 7. File ▸ *Save As…*, restart, File ▸ *Open…*, tab 1 →
*Connect / refresh* → *Check against sources*: all rows *current*.
