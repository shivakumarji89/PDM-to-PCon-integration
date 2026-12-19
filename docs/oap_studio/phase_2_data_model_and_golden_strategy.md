# MK OAP Studio — Common Data Model and Golden Test Strategy (for review)

**Date:** 2026-12-18 (updated 2026-12-19) · **Status:** DESIGN FOR REVIEW — no generation engine has been started. Superseded in detail by `phase_2_model_and_id_allocator_proposal.md` (milestone M1); gap cases are done (`golden_reference_inventory.md` §4); the home tile was approved and implemented (§7).
**Basis (clean-room):** OAP 1.6.1 spec (`docs/04_Reference/Engineering_Reference/09_OAP.md`), the shipped API documentation, and independently generated reference outputs (below). No Create OAP executable component was decompiled, disassembled or inspected.

---

## 1. Golden collection result (done, local only)

Location: `C:\OAP_Investigation\golden\` — **not in the repository, not committed, not redistributed** until EasternGraphics permissions are confirmed.

* Tool: licensed Create OAP 3.0.1, normal CLI use: `create_oap generate -p <data> -f config_oap.py --no-build-ebase`, one isolated copy per case. Runner: `tools/oap_investigation/run_golden_case.py` (mine; contains no vendor code).
* **16 of 16 documented examples covered → 21 runs, all exit 0** (`MANIFEST.json` holds SHA-256 of every input and output file):
  01 articles · 02 metatypes · 04 manual interactor · 05 texts (with a pre-existing `oap_text.csv` input) · 06 images · 07 method calls · 08 siblings (explicit) + 08 siblings (metatype) · 10 reuse existing objects · 11 objects · 12 3D · 13 split config (helper module) · 14 show media · 15 dim change · 16 property editors · 17 messages · 18 choicelists ×5 (list, tiles, list+image, custom size, cascade).
* Data trees: examples 01,04–07,10–18 use a bare `man/series` tree (no OFML data needed); 02 and 08-mt use a **copy** of the HMX `layout_studio` metatype tables (read-only source; copy made per run).
* Each run emits all 22 tables (+ `oap.inp_descr`, + image files where used) — including empty ones.

### Documentation defects found by running the examples (record, do not replicate blindly)
1. `oap.default_objects[...]` exists only inside `main()`; the doc's module-level `OapMethodCallContext(... default_objects["self"])` raises `KeyError`.
2. Doc uses `default_objects["father"]`; the key is **`parent`** (others: `self`, `top`).
3. Doc uses `oap.NumTripel(...)`; it is the class `NumTripel(oap, ...)`.
4. Doc shows `Interactor("name", Symbol)` without `oap`.
5. Without `set_available_languages(...)` and without a DSR the run fails ("no language section found").
6. The doc's `10_reusing` example triggers a tool validation message: *PropEdit "…" must be last in list* — a rule the docs only state in the spec.

### Output conventions observed (black-box; all [GOLDEN] unless noted)
| Aspect | Observation |
|---|---|
| Files | `oap_<table>.csv`, CRLF line endings, `;` separator, `"`-quoting only when needed, **all tables always written** (empty ones too); `oap_version.csv` = `1.6` |
| Banner | grouped blocks with `####…` / `# <group>` comment headers (interactors grouped by SymbolType then SymbolSize; actions grouped by type) |
| Type | `Type(oap,"SE_Table")` → `OAP_SE_Table`; row `OAP_x;;;;;IA_a,IA_b` |
| Mapping | `Article2Type`: `MN;SERIES;123456;None;;OAP_x`; `Metatype2Type`: `hmx;layout_studio;MT_LS_Desk;None;;OAP_x` (var_type default `None`) |
| ID prefixes | `IA_` interactor · `AC_<kind>_<name>` (`NA` NoAction, `PC` PropChange, `PE` PropEdit, `CO` CreateObj, `SM` ShowMedia, `choice` ActionChoice, `call` MethodCall) · `ACH_` choice · `ACL_` list · `CO_` · `PC_` · `PE_`/`PE_PR_` · `DC_` · `XM_` · `MSG_` · `TXT_` · `IMG_` · `NT_` · `OB_` · `MC_<basename>_<method>[_<encoded args>]` |
| Method-call IDs | args encoded (`@Width`→`___40Width`, class-type suffix `_s`); object/method-call args → `_<16-hex hash>`; identical calls reuse the ID |
| Positions | every `Interactor` gets a `SymbolDisplay`+`NT_<name>` row (default 0,0,0) even if `set_position` is never called |
| Texts | rows `TXT_x;<lang>;value`; default row `TXT_x;;TXT_x`; obsolete ids prefixed **`__unused__`** and kept; language update modes control placeholder rows |
| Images | `images/<lang\|default>/<size>-dpr<1\|2>/<name>.png`; custom size dir `custom-dpr1`; missing images are created white and scaled from lower dpr |
| ChoiceLists | `ACH_x;TXT_title;<List\|Tile>;<size>;ACL_x`; `ACL_x;<1-based index>;<cond>;<action>;<text>;<image>`; nested lists via an `AC_choice_<name>` action row |
| Objects | `OB_self`, `OB_parent`, `OB_top` always emitted; MethodCall objects `OB_x;MethodCall;AC_call_…` |
| Validation | at least: PropEdit must be last in an interactor's action list (message printed; run still exit 0 → *warning*, not error) |

---

## 2. Design goals / constraints
* Support **OCD articles**, **Metatype articles**, and **mixed projects**; every article keeps its **source identity** end to end.
* **Read-only** integration with the existing OCD and Metatype services (no edits to them, no PDM connection).
* Independent of Create OAP at runtime; `ebmkdb.exe` only as an *optional, user-supplied* build adapter, never bundled.
* The model is a **neutral intermediate representation (IR)** that maps 1:1 to the OAP tables; generation = pure function `OapProject → {table: rows}` so it is golden-testable without UI.

## 3. Package layout (all new files)
```
models/oap_studio/
    source.py        SourceKind, OapArticleRef, SourceFingerprint
    project.py       OapProject, OapType, ProjectSettings
    objects.py       Interactor, SymbolDisplay, Action(+kinds), ActionChoice/List, PropEdit, ...
    expr.py          OapExpr (BoolExpr/NumExpr strings), MethodCallSpec, OfmlSymbol
    texts.py         TextRef, ImageRef, LanguageSettings
    findings.py      Finding(severity, code, message, where)
services/oap_studio/
    sources/         base.py (ArticleSource Protocol), ocd_source.py, metatype_source.py   # read-only adapters
    ids.py           IdAllocator (naming rules from §1)
    tables.py        IR → table rows (one pure function per table)
    csv_writer.py    CRLF/banner/grouping rules
    validate.py      rules (§6)
    build_adapter.py EbaseBuildAdapter Protocol; ebmkdb_adapter.py (optional, path from user settings)
```

## 4. Core types (sketch)
```python
class SourceKind(str, Enum):  OCD = "ocd";  METATYPE = "metatype"
class VarCodeType(str, Enum): NONE = "None"; EXPR = "Expr"; PVC = "PVC"

@dataclass(frozen=True)
class OapArticleRef:                       # identity of ONE article, never merged away
    source: SourceKind
    manufacturer: str
    series: str
    article_nr: str
    metatype_id: str | None                # METATYPE only (go_articles id)
    var_type: VarCodeType = VarCodeType.NONE
    variant: str = ""
    origin: str = ""                       # file+line / dataset id for traceability
    @property
    def key(self) -> tuple[str, str, str, str]:   # (source, man, series, article)

@dataclass
class OapType:
    name: str                              # "SE_Table" -> id "OAP_SE_Table"
    articles: list[OapArticleRef]          # mixed kinds allowed
    oam_classes: list[str]                 # ::man::series::Class  (add_articles_by_oam equivalent)
    interactors: list[Interactor]

@dataclass
class OapProject:
    manufacturer: str; series: str
    languages: LanguageSettings
    types: list[OapType]
    objects/actions/texts/images: registries keyed by *name* (ids are derived, not stored)
```
Key decisions:
1. **IDs are derived, names are stored.** Matches Create OAP's naming-based model; the `IdAllocator` is the single place that knows prefixes and collision handling (golden-tested).
2. **Article identity ≠ table granularity.** `OapType.articles` holds articles; emission groups OCD refs into `Article2Type` rows (one per article) and Metatype refs into `Metatype2Type` rows (deduplicated by `(man, series, metatype_id, var_type, variant)`). The UI must show the grouping.
3. **Expressions are opaque strings** in Phase 2 (`OapExpr`), validated syntactically only; property-key references are checked against the source adapters.
4. `OapProject` serialises to JSON (round-trip tested) — the project file is the persistence format; no DB.

### 4.1 Source adapters (read-only)
```python
class ArticleSource(Protocol):
    kind: SourceKind
    def list_articles(self, scope) -> Iterable[OapArticleRef]: ...
    def properties(self, ref: OapArticleRef) -> Sequence[OapPropertyView]: ...   # key, labels{lang}, class, values, editable
    def oam_class_articles(self, fq_class: str) -> set[str]: ...
```
* `OcdSource` wraps `services/ocd_engine` (`OcdCatalogueService.list_articles`, `OcdCsvLoader` → `build_article_model` → `PropertyDef/ValueDef`, labels per language).
* `MetatypeSource` wraps `services/metatype` (`MetatypeArticleService.reconcile` → `ArticleRow.identity`/roles, `models/metatype_series.SeriesInspection`).
* Both are constructed with the existing service/context objects and expose **no write path**. A unit test asserts that neither adapter module imports a writer/staged_writer/`pdm_service`.

### 4.2 Mixed-source rules
* One article may appear once per type; the same `(man, series, article)` in two types → error `OAP-DUP-ARTICLE`.
* Same article present from both OCD and Metatype → warning `OAP-SRC-OVERLAP` (user picks the owning source; the other is excluded from mapping tables but kept in the project for reference).
* Property pickers show the **union** of properties over the type's articles and mark each with the source kinds that provide it; a property missing from some members → warning `OAP-PROP-PARTIAL`.

## 5. Golden test strategy
**Principle:** Create OAP output is the oracle; the oracle is generated locally and never shipped.

| Level | What is compared | Normalisation | Gate |
|---|---|---|---|
| L0 byte-exact | each `oap_*.csv` of a case | none (CRLF, banners, order) | target for all 21 cases |
| L1 semantic | parsed rows per table as multisets, comments ignored | strip comments/blank, order-insensitive | minimum bar if L0 blocked by ordering rules |
| L2 structural | referential integrity of ids across tables, counts | — | always on |
| L3 images | directory/file names and dimensions only | — | images |

* **Inputs as IR fixtures:** each golden case gets a hand-translated `OapProject` JSON (`tests/oap_studio/fixtures/<case>.json`, *our own* data, committable). Expected outputs stay in `C:\OAP_Investigation\golden\out` and are located by env var `OAP_GOLDEN_DIR`; **tests skip with a clear message when it is unset**, so CI and other machines are unaffected and nothing proprietary enters git.
* **Synthetic oracle-free tests** (committable): ID allocation, escaping, quoting, ordering, validation rules, JSON round-trip, mixed-source emission, adapter read-only guard.
* **Coverage matrix** (golden tables ↔ cases): `Type`,`Article2Type`(01) · `Metatype2Type`(02,08mt) · `Interactor/SymbolDisplay/NumTripel`(04,12) · `Action/PropChange`(04,10,11,18) · `ActionChoice/ActionList`(18a–e) · `PropEdit2/Props/Classes`(16) · `CreateObj`(08) · `MethodCall/Object`(07,11,17) · `Message`(17) · `ExtMedia`(14) · `DimChange`(15) · `Text`(05) · `Image`(06,18) · `Version` all.
* **Gaps to fill before engine freeze** (cheap, do while licence is valid, i.e. **before 30 Dec**): `PropEdit` with property *classes* conditions; `Article2Type` with `PVC`/`Expr` var types and `MetaType2Type.prop_var_code`; `ObjectCategory.MethodCall` positions via `set_position_expr`; `add_articles_by_oam`; multi-language text/image sets with `LanguageUpdateMode` variants; `ExtMediaType.PIM`; ID collisions (same name twice) and names with special characters; a negative case per validation rule. I can script these the same way (≈ ½ day). **DONE 2026-12-19** (47 runs; results in `golden_reference_inventory.md` §4; `ExtMediaType.PIM` remains uncovered because the tool documents it as unsupported).
* **Phase 2 exit criterion:** all L0/L1 golden cases green + mixed-source fixture produces exactly the union of the OCD-only and Metatype-only outputs.

## 6. Validation rules (initial set, each cites spec or golden)
`PropEdit` last in action list (golden 10) · single interactive action per list (spec §4.2) · `SelectObj` last · `DimChange`/`Message`/`ShowMedia` alone in list · every referenced id exists · `Version` row present · interactor needs ≥1 action (spec) · unique ids · language list non-empty · ebase build step only when adapter configured.

## 7. Integration with the Workbench (authorised changes only)
* `core/modules.py`: **`WorkbenchModule.OAP_STUDIO` + `ModuleItem("MK OAP Studio")` added; no workflow steps registered** → the existing shell shows the module placeholder (no PDM page is entered). The legacy `OAP` placeholder module is untouched.
* `ui/main_window.py`: **no change required** — the existing no-steps path already routes a module with no workflows to the placeholder shell, and `_SHELL_MODULES` is derived from the enum. The file also contains your uncommitted edits, so I left it alone.
* **Resolved 2026-12-19:** the existing "04 OAP" tile in `ui/pages/module_home_page.py` now opens MK OAP Studio (same position, geometry and styling; only the module and its description text changed). Navigation is covered by `tests/test_oap_studio_integration.py`.

## 8. Risks / open questions for the review
1. **Ordering/banner rules** (L0) are inferred from 21 runs; more variants may be needed — mitigated by the gap list in §5.
2. **IDs for long/odd names** (hash suffix lengths, escaping of non-ASCII) unverified → add golden cases.
3. **`oap.inp_descr`** was produced by the tool as normal output; its redistribution status is unconfirmed → treated as golden (local), and the format version `1.6` descriptor should be sourced from the OAP spec package for the product.
4. Golden data contains one HMX metatype copy (02, 08mt): internal data, local only.
5. Licence expiry **30 Dec 2026**: complete the §5 gap runs first; the runner and case generator are rerunnable only while the licence is valid.
6. The home-page tile decision (§7).

## 9. Approval requested
Please review: (1) the IR/ID design (§3–4), (2) the golden levels and the `OAP_GOLDEN_DIR` skip mechanism (§5), (3) the extra golden cases (§5 gaps), (4) the tile decision (§7). No engine code will be written until you confirm.
