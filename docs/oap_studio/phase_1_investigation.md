# MK OAP Studio — Phase 1 Investigation

**Date:** 2026-12-18 · **Status:** Phase 1 PARTIAL — one blocker (§3) needs a decision before Task 2 can proceed.
**Scope rule followed:** no PDM connection, no changes to existing Workbench modules, original Create OAP installation untouched (read-only), nothing committed.

Evidence labels: **[EXE]** confirmed through executable analysis · **[DOC]** confirmed through shipped documentation · **[DATA]** confirmed from real OAP output on this machine · **[SPEC]** from the OAP 1.6.1 spec already in the repo · **[INF]** inferred · **[UNK]** unknown.

---

## 1. Executive summary

* Create OAP 3.0.1 is a **script runner**, not a form-based editor. The user writes `config_oap.py`; `create_oap generate -p <data> -f config_oap.py` executes it, emits `oap_*.csv` tables and `oap.inp_descr`, then builds `oap.ebase` with the bundled `ebmkdb.exe`. [DOC]
* Everything an independent engine must produce is defined by the **public OAP 1.6 table spec** (already consolidated in `docs/04_Reference/Engineering_Reference/09_OAP.md`) and is visible in real tables in `C:\Users\siaoca\Downloads\oap_*.csv`. [SPEC][DATA] The replacement therefore needs **no recovered code** to be format-compatible.
* **Blocker:** the EasternGraphics licence prohibits decompiling/disassembling/analysing the software and prohibits using any such findings to build a similar program (§3). **Task 2 (bytecode recovery) was not performed.** A clean-room route covers the same ground from documentation and real output (§3.3).
* Workbench already has a placeholder `OAP` top-level module (`core/modules.py`) and clean read paths for OCD (`services/ocd_engine/catalogue.py`, `csv_loader.py`) and Metatype (`services/metatype/*`). A mixed-source design needs only **additive** code (§8).

---

## 2. Task 1 — Inventory

Machine-readable output (kept out of git; `docs/oap_studio/_local/` is untracked and I have not staged it):

* `docs/oap_studio/_local/create_oap_inventory.json` — 898 files, SHA-256 per file
* `docs/oap_studio/_local/create_oap_extracted_inventory.json` — PyInstaller extraction (11 files)
* Generator: `tools/oap_investigation/inventory.py` (metadata only; hashes bytes, never parses or disassembles)

| Category | Files | Bytes |
|---|---:|---:|
| python-bytecode (.pyc) | 525 | 9.7 MB |
| python-extension (.pyd) | 24 | 14.0 MB |
| dll | 47 | 21.2 MB |
| exe | 3 | 1.6 MB |
| documentation (.html) + doc assets | 99 + 36 | 6.9 MB |
| fonts / images / translations | 80 / 47 / 2 | 19.6 MB |
| legal PDFs / docx | 5 | 0.4 MB |
| resource (`oap.inp_descr`) | 1 | 8 KB |
| JSON / XML / database files | **0** | — |

**Entry point** [DOC — package metadata, not bytecode]: `entry_points.txt` → `create_oap = create_oap.create_oap:main`. Frozen launcher: `create_oap.exe` → `run_create_oap.pyc` (PyInstaller-frozen; Python 3.13 per package metadata).

**Application package** `_internal/create_oap/`: `__init__`, `__main__`, `create_oap` (199 KB — the whole application), `licensing`, `ofml`, `utils`, `data/resources/oap.inp_descr`, `data/tools/windows-amd64/ebmkdb.exe`.

**Bundled EasternGraphics libraries** [DOC — dist-info METADATA]: `egr_mti_core 3.0.0` (metatype/OCD/OAM/ODB/DSR reader, documented), `egr_cobra 0.1.1` (needs `ply`), `egr_database 0.1.1`, `egr_el 0.1.2`, `egr_utils`. Third-party: Pillow, PyYAML, six, ply, Python 3.13.

**Not present:** no JSON/XML/DB/template files. Create OAP carries no schema files other than `oap.inp_descr`; all structure lives in code and in the OAP spec.

---

## 3. Task 2 — BLOCKER: licence limits on bytecode analysis

### 3.1 Evidence
`C:\OAP_Investigation\Create OAP\legal\pCon-Software-License_Terms_EN.pdf`:

* **§2.1(c)** prohibits to "reverse engineer, analyze, examine, decompile or disassemble the software".
* **§2.1(g)/(h)** prohibit circumventing copy protection and modifying code.
* **§2.2** keeps §69e UrhG intact: translation of code forms is allowed only to establish interoperability of an independently created program, and information so obtained "must not be used or disclosed to third parties for purposes other than those specified". It is "prohibited to use the information for the production or marketing of a program with the same or substantially similar form of expression".
* §6.2: German law, venue Erfurt.

### 3.2 Why I stopped
The brief asks for decompilation/disassembly of `create_oap.pyc`, recovery of class/method signatures, and then an independent replacement. That is outside §2.2 as written (replacement of the same functionality; information easily obtainable elsewhere — the vendor publishes the OAP spec and API docs). This is a contractual and legal-exposure decision for MillerKnoll/the licence holder, not something to settle by tooling. I did **not** run any decompiler, disassembler, `dis`, `marshal` or string-extraction on any `.pyc`/`.pyd`/`.exe`, and did not open `licensing.pyc`. **Licensing was therefore not examined at all**; nothing here bypasses it.

### 3.3 Clean-room alternative (proposed, zero licence exposure)
Replace "recover from bytecode" with three independent sources, which together give the same behavioural specification:

1. **Public API documentation** shipped with the product (95 pages, parsed — §5).
2. **OAP 1.6.1 spec + OAP-Styleguide + AppNote + methods4OAP** (already in repo; §4).
3. **Real generated output** (`oap_*.csv`, 19 files in Downloads) as black-box golden data; plus, if licensed use continues until 30 Dec, running the tool normally on prepared `config_oap.py` inputs and diffing output (normal use, not analysis of the program).

Clean-room hygiene: the people writing the engine work only from 1–3; any vendor-code-derived notes are not created.

### 3.4 Decision needed from you
Choose one: **(a)** proceed clean-room only (recommended; no action needed); **(b)** obtain written authorisation/clarification from EasternGraphics (legal/procurement) before any bytecode work — I will then execute Task 2 as specified; **(c)** you accept the risk and instruct me explicitly — I'd still recommend (a)/(b) first, because the exposure is to the licensee organisation, not just to this session.

Tasks 2 and the parts of Tasks 4/5 that depend on it are marked **[UNK — blocked]** below.

---

## 4. Task 4 — Data and output formats

### 4.1 Generated formats
| Artifact | Producer | Format | Evidence |
|---|---|---|---|
| `oap_<table>.csv` | Create OAP | `;`-separated, `#` comments, UTF-8 | [SPEC][DATA] |
| `oap.inp_descr` | Create OAP (`--wip`) | EBase input description, shipped copy not read | [DOC]; content [UNK — see §3.2] |
| `oap.ebase` | `ebmkdb.exe` (`--be`) | EBase binary DB | [DOC] |
| `oap_text.csv` translations; image dirs `default/` or per-language | Create OAP | texts keyed `{text-id:{lang:…}}`; PNG at dpr 1,2 | [DOC] |

`oap.inp_descr` is a vendor file inside the licensed software; its content is also derivable from the public per-version `oap_<maj>_<min>.inp_descr` named in the OAP spec §6. Obtain it from the spec package, not from the install.

### 4.2 Real output observed (`Downloads\oap_*.csv`, version `1.6`, written 18 Jul 2025) [DATA]
`oap_version` (1.6), `type` (2 rows), `article2type` (1), `metatype2type` (10), `interactor` (~30), `symboldisplay` (~23), `numtripel` (21), `action` (~154), `actionchoice` (4), `actionlist` (~42), `propchange` (~36), `propedit2` (1) + `propeditprops` (~21), `createobj` (1), `methodcall` (~70), `object` (5), `text` (~193), `image` (17). Not present in the sample: `DimChange`, `Message`, `ExtMedia`, `PropEditClasses`.

Observed row shapes (column meaning cross-checked with spec §4):
* `Article2Type`: `HMX;LS;LS-PG;PVC;;OAP_DESK_PG` → man; series; article; var-type; variant; type.
* `Metatype2Type`: `hmx;layout_studio;MT_LS_Desk;None;;OAP_DESK` → man; series; metatype; var-type; variant; type. **Both mapping tables are present in the same data set — mixed sources are already normal OAP practice.**
* `Type`: `OAP_DESK ; ; ; ; ;IA_AddExtension,IA_DelExtension,IA_Width` → trailing field = interactor ID list.
* `ActionChoice`: `ACH_Add_DESK ; ;Tile ;small ;ACL_EXTENSION` → view type, image size, action list.
* `CreateObj`: `…;Explicit;::hmx::layout_studio;GEPBE;;DataDefined;OB_self;ApLS_OAP_R;`.
* Generated files carry `####…` banner + `# <section>` comment lines; the generator emits grouped, commented blocks.

---

## 5. Task 3 — Documentation analysis (95 HTML pages parsed)

Converted with `scratchpad/h2t.py` (stdlib `html.parser`). Findings:

**Configuration contract** [DOC]: `config_oap.py` must define `requires_create_oap` ("3.0.1"; same major = compatible), `oap_man`, `oap_series`; `data_man` (DataManager) is injected with `set_default_epdf_prefix/distri/version`; user code runs in `main()`. Injected names: `oap`, `Type`, `OapMethodCallContext`, `Interactor`, `Symbol`, `Object_MethodCall`, `NumTripel` plus 14 enums (3.0.0 narrowed implicit scope).

**Public API surface (~220 documented members):**

| Group | Members |
|---|---|
| `OAP` factory | `create_interactor_{propedit,choicelist,delete,message_static,message_dynamic}`; `create_action_{choicelist,createobj,delete,dimchange,message,no_action,propchange_set_{value,visibility,editability},propedit,show_media}`; `create_propedit`, `create_symboldisplay`, `create_methodcall`, `create_message_from_{text,action}`; `get_or_create_{text,image_set}`; language API (`get/set/add_available_language(s)`, `get_languages_from_dsr`, `get/set_language_update_mode(s)`); `read_texts_from_file`, `build_ebase` |
| Mapping | `Type.add_article / add_metatype / add_articles_by_oam`; `Article2Type`(oap,man,series,artno,var_type,variant); `MetaType2Type`(…,mt_name,var_type,variant,prop_var_code,mt) |
| IdObjects | Action (+ `_ActionChoice,_CreateObject,_DeleteObj,_DimChange,_PropChange,_PropEdit,_SelectObj,_ShowMedia,_Message,_MethodCall,_NoAction`), ActionChoice, ActionList(+Item, `add_item/add_nested/copy`), CreateObj (`set_create_clone/explicit/explicit_from_mt_article/position_datadefined`, `generate_metatype_varcode`), DimChangeSet/Entry, ExtMedia, ImageSet, Interactor (`set_position/_expr`, `set_hidden_mode`, `add/get/insert/reorder_actions`, `get_actionlist`), Message, MethodCall, NumTripel, Object(+`_MethodCall`), PropChange, PropEdit(+Prop/Class), Text, Type |
| Enums (22) | ActionChoiceViewType{List,Tile}, ActionType(11), ArtSpecMode{Self,Explicit}, AttachAreaGeoType, DimChangeDimension(9), ExtMediaType{PIM,YouTube}, ImageSize{tile_small/medium/large,list_default,custom()}, LanguageUpdateMode, MessageType, MethodCallType{Instance,Class}, ObjectCategory{Self,ParentArticle,TopArticle,MethodCall}, OffsetType{Tripel,Expr}, PolyLineRasterType, PosRotMode{DataDefined,AttachAreas}, PropChangeType{Value,Visibility,Editability}, StateRestriction{None_,Visible,VisibleEditable}, Symbol{Direction(7),Orientation(6),Size(3),Type(35)}, VarCodeType{None_,Expr,PVC} |
| Naming | Every object has a *name* → ID generated "according to the OAP-styleguide"; `oap.interactors['name']`, `oap.actions[…]`, … dictionaries |

Documented limitations: same action cannot be added twice to an interactor; hidden_mode defaults to 1; positions in metres; `Article2Type`/`MetaType2Type` `VarCodeType` default changed PVC→None_ in 3.0.0 (breaking).

**Gaps / not documented** [UNK]: exact ID-generation algorithm (styleguide prefixes visible in data: `IA_`, `AC_`, `ACH_`, `ACL_`, `CO_`, `OB_`, `PE_`, `NT_`, `TXT_`), table row ordering, comment banner rules, validation performed before write, `AttachAreas`/`PolyLineRasterType` output (spec: "not yet supported"), error messages, `ebmkdb` arguments.

Examples read: 16 example pages (articles, metatypes, manual IA, PropEdit, CreateObj, texts, images, methodcalls, choicelists/tiles/cascading, siblings, 3D interactors, ExtMedia, DimChange, external classes).

---

## 6. Task 5 — Feature inventory and classification

| Feature | Status | Class. |
|---|---|---|
| OAP types; article→type; metatype→type; OAM class→type | documented + data | DOC, DATA |
| Interactors (propedit, choicelist, delete, message static/dynamic, manual) | documented; propedit/choicelist/manual in data | DOC, DATA |
| Symbols (35 types, 3 sizes), symbol displays, 3D, view angles | documented | DOC, DATA |
| Actions (11 types) | documented; 8 of 11 in sample data | DOC, DATA |
| Property editors (`PropEdit2`, props, classes, state restriction) | documented | DOC, DATA (classes not in sample) |
| Choice lists: list, tiles, list+images, custom image size, cascading | documented | DOC, DATA |
| Dimensions (`DimChange`) | documented, not in sample | DOC |
| Conditional logic (BoolExpr/NumExpr; `methodCall(AC_…)`) | spec appendix A; used in data | SPEC, DATA |
| Object operations (predefined self/parent/top; MethodCall objects; CreateObj clone/explicit/MT article) | documented | DOC, DATA |
| Method calls (instance/class; context helper) | documented | DOC, DATA |
| Texts & translations (fallback, CreateMissing/RemoveUnknown/Full update modes) | documented; text CSV in data | DOC, DATA |
| Images (sizes, dpr 1/2, per-language, auto-scale, white placeholder) | documented | DOC, DATA |
| Validation (pre-write checks, error behaviour) | **not documented** | UNK — blocked (§3) |
| Export: CSV + inp_descr + ebase | documented | DOC |
| Licensing mechanism in Create OAP | `licensing.pyc` exists; behaviour not examined | UNK — by decision |
| Internals (algorithms, ID generation, caches, `ofml.pyc`, `utils.pyc`) | not examined | UNK — blocked |
| Attach areas / smart snapping | spec: not yet supported | SPEC |

Nothing is classified "confirmed through executable analysis" — by decision (§3).

---

## 7. Dependencies and licensing considerations

* **Runtime independence (decision 8):** MK OAP Studio must not import `create_oap` or `egr_*`. The one outstanding dependency is **`ebmkdb.exe`** (EBase compiler). Whether it may be redistributed or called from a separate product is **unknown**; pCon/OFML SDK tools may carry their own terms. Plan: generate CSV + `inp_descr` natively (no dependency) and treat `oap.ebase` build as a pluggable step (user-supplied `ebmkdb` path, or EGR tool from the licensed OFML SDK). [UNK / risk R2]
* **Licence deadline 30 Dec 2026:** 12 days from today. Anything requiring the installed tool (golden-output generation for diffing) must be captured **before** then; this is normal licensed use, not analysis.
* No licensing bypass is proposed or needed.
* Keep `C:\OAP_Investigation` content and the `_local/` inventories out of git (inventories carry SHA-256 of vendor files).

---

## 8. Task 6 — Workbench integration design

### 8.1 What exists (read-only inspection)
* **Module shell:** `WorkbenchModule.OAP = "oap"` with title "OAP", workflow `(WorkflowStep.PRODUCT,)`; `ui/pages/module_placeholder_page.py`. (`core/modules.py`)
* **OCD side:** `services/ocd_engine/` — `OcdCatalogueService.scan() → CatalogueScan`, `list_articles(program, series_id) → [OcdArticle]`, `OcdCsvLoader → OcdDataset`, `build_article_model(dataset, article_nr) → ArticleModel` (`PropertyDef`, `ValueDef`, `ClassDef`, relations, scope C/R/RG/RV, labels per language).
* **Metatype side:** `services/metatype/` — `MetatypeRepositoryService.scan`, `MetatypeTableLoaderService.load_family`, `MetatypeArticleService.reconcile(series) → ArticleReconciliation` (`ArticleRow.identity = (man, program, article)`, roles `metatypeid/configid/childparentid`); `models/metatype_series.py` (`SeriesInspection`, `PropertyRef`).
* **Models:** `models/article.py`, `property*.py`, `option*.py`, `metatype_*.py` — none OAP-specific.
* **PDM:** not used and not needed (OAP tables derive from OFML data on disk).

### 8.2 Proposed architecture (additive only)
```
models/oap_studio/        project.py  article_ref.py  tables.py  ids.py
services/oap_studio/
    sources/              base.py (ArticleSource protocol) · ocd_source.py · metatype_source.py
    engine/               builders.py (interactor/action/…)  idgen.py  texts.py  images.py
    tables/               writers (one per OAP table)  version.py  validate.py
    output/               csv_writer.py  inp_descr (from spec)  ebase_step.py (pluggable)
ui/pages/oap_studio_*.py  (replaces module placeholder content only for the OAP module)
```
Core types:
```python
class SourceKind(str, Enum): OCD="ocd"; METATYPE="metatype"
@dataclass(frozen=True)
class OapArticleRef:            # identity is never lost
    source: SourceKind
    manufacturer: str; series: str; article_nr: str
    metatype_id: str | None     # METATYPE only (from go_articles)
    var_type: VarCodeType = None_   # PVC | Expr | None_
    variant: str = ""
    source_ref: str             # file + line / dataset id, for traceability
```
`ArticleSource` protocol (read-only adapters wrapping existing services — no logic duplicated):
* `list_articles(scope) -> Iterable[OapArticleRef]`
* `properties(ref) -> Sequence[OapPropertyView]` (key, label per lang, class, values, editability) — OCD adapter maps `ArticleModel`, Metatype adapter maps `SeriesInspection`/`ArticleReconciliation`.
* `oam_class_articles(fq_class)` for `add_articles_by_oam`.

### 8.3 Mixed-source project
* An `OapProject` holds `types: dict[type_id, OapType]`; each `OapType` has an ordered list of `OapArticleRef`s of **either** kind plus its interactors.
* Table emission: refs with `source=OCD` → `Article2Type` rows (one per article); `source=METATYPE` → deduplicated by `(man, series, metatype_id, var_type, variant)` → `Metatype2Type` rows. A type may emit both (confirmed normal in real data). The per-article identity is retained in the project; the **table granularity differs** (articles vs metatypes) — the UI must show that grouping so users aren't surprised that one Metatype row covers many articles.
* Property pickers (PropEdit, PropChange) read via the source adapter of the selected ref; for a type with mixed sources the picker shows the union and flags properties absent in some members (validation warning W-OAP-PROP-NOT-IN-ALL-SOURCES).
* Conflict rules: same article in two types → error; same `(man, series, article)` from both OCD and Metatype → warning, OCD wins only if user chooses.

### 8.4 Changes touching existing code (need your approval, all tiny)
1. `core/modules.py`: extend `MODULE_WORKFLOWS[WorkbenchModule.OAP]` with new `WorkflowStep` members. (Currently only `PRODUCT`.)
2. `ui/main_window.py`: route the OAP module to the new page instead of the placeholder.
Everything else is new files; no existing service/model is edited.

---

## 9. Feature comparison (target vs Create OAP)

| Capability | Create OAP | MK OAP Studio |
|---|---|---|
| Authoring | Python script | GUI + project file, optional script/JSON export |
| Sources | OCD articles, Metatypes, OAM classes | OCD + Metatype per-article, mixed in one project |
| Table output | CSV | CSV (byte-compatible target, verified against golden data) |
| ebase build | bundled `ebmkdb.exe` | pluggable external step (R2) |
| Validation | unknown | explicit rules from spec (referential integrity, single-interactive-action, PropEdit last, SelectObj last, Version row, ID uniqueness) |
| Texts/images | yes | yes (+ missing-translation report) |
| Licensing | per-seat licence | none; no runtime dependency |

---

## 10. Unknowns and risks

| ID | Item | Impact | Mitigation |
|---|---|---|---|
| R1 | Task 2 blocked by licence §2.1(c)/§2.2 | cannot recover internals | clean-room (§3.3) or written authorisation |
| R2 | `ebmkdb.exe` redistribution / alternative EBase writer | no `oap.ebase` out-of-box | CSV first; user-supplied compiler path; ask EGR |
| R3 | Exact ID-generation and row-order rules | non-identical output vs Create OAP | derive from styleguide + golden CSVs; accept semantic (not byte) equality if unresolved |
| R4 | `oap.inp_descr` per OAP version source | cannot write descriptor | obtain `oap_1_6.inp_descr` from OAP spec package |
| R5 | Golden data covers only ~15 of ~25 tables | untested emitters | capture more outputs before 30 Dec using normal licensed runs |
| R6 | Mixed-source table granularity (article vs metatype) | user confusion | UI grouping, validation messages |
| R7 | Sample CSVs are one customer's project (Layout Studio) | over-fitting | treat as examples; test on additional series |
| R8 | OAP spec items "not yet supported" (attach areas) | out of scope | exclude explicitly |

---

## 11. Phase 2 plan (not started — awaiting §3.4 decision)

1. **P2.0 (before 30 Dec):** capture golden outputs — run licensed Create OAP on prepared `config_oap.py` scripts (each feature in isolation; the docs' 16 examples are ideal) against a copy of an OFML data tree; store input+output pairs under `tests/oap_golden/` (confirm redistribution rights first; keep private if unsure).
2. **P2.1** models + `OapArticleRef` + source adapters (read-only wrappers of existing OCD/Metatype services).
3. **P2.2** table writers for the 15 observed tables, golden-diff tests; then remaining tables from spec.
4. **P2.3** ID generator + text/image handling.
5. **P2.4** validation rules (§9) with spec citations.
6. **P2.5** UI page (project, types, interactor builder, preview of tables), after §8.4 approval.
7. **P2.6** pluggable ebase step.
Time limits per project testing rules (60 s focused / 120 s group / 180 s full).

---

## 12. Appendix — Files inspected and tools used

**Read in full or in part:** `Create OAP\doc\**\*.html` (95 pages incl. `create_oap/*`, `idobjects/*`, `enums/*`, `examples/*`, `first_steps/*`, `egr_mti_core/*`, `version_history`); `legal\pCon-Software-License_Terms_EN.pdf`; `_internal\*-dist-info\METADATA` and `entry_points.txt` (create_oap, egr_cobra, egr_database, egr_el, egr_mti_core); `Downloads\oap_*.csv` (heads); repo: `docs/04_Reference/Engineering_Reference/09_OAP.md`, `core/modules.py`, `services/ocd_engine/{model,catalogue,csv_loader}.py`, `services/metatype/*` (signatures), `models/{article,metatype_articles,metatype_creation}.py`.
**Listed/hashed only (not parsed):** all 898 files under `Create OAP`, 11 under `create_oap.exe_extracted`.
**Not opened:** every `.pyc`, `.pyd`, `.dll`, `.exe`, `oap.inp_descr`, `licensing.pyc`.
**Tools:** PowerShell/Bash listing, Python 3.12 stdlib (`html.parser`, `hashlib`, `json`), `pdftotext`, `grep`.
**Modified in repo:** added `docs/oap_studio/phase_1_investigation.md`, `tools/oap_investigation/inventory.py`, untracked `docs/oap_studio/_local/*.json`. Nothing committed. Original installation unchanged.
