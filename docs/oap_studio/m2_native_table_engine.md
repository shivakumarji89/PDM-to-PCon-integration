# MK OAP Studio M2 — native OAP 1.6 table engine

**Status 2026-12-19:** implemented, all 22 tables, uncommitted. Clean-room: built from the OAP 1.6.1 specification, the golden inventory and independently collected reference outputs only. No Create OAP binary or internal was inspected; nothing here imports or calls Create OAP, `ebmkdb`, the PDM or a UI module.

## 1. Architecture

```
OapProject (M1: articles, types, bindings)  ┐
OapDesign  (M2: interactors, actions, ...)  ┴─▶ generate_tables() ─▶ GeneratedTables (22 csv + oap.inp_descr)
```

| File | Role |
|---|---|
| `models/oap_studio/design.py` | `OapDesign` + value objects. Allocates every id once through the M1 `OapIdAllocator` (illegal characters, per-table uniqueness, case-only clashes → `DesignError` with the M1 finding). Builders mirror what an author does: `add_interactor`, `add_prop_change`, `add_choice`, `method_call`, `make_3d`, ... |
| `services/oap_studio/oap_tables/csvfmt.py` | Shared serialiser: UTF-8, no BOM, `;`, CRLF after every line, NFC, quote only on `;` `"` CR LF; banners; strict `parse` inverse. |
| `.../schema.py` | Explicit schema of the 22 tables: spec names and order, role (key / mandatory / optional), EBase name and type, `tolerated_empty`, `key_optional`, uniqueness key, EBase indexes. |
| `.../writers.py` | One writer per table (`WRITERS`), pure functions of a `WriterContext`; deterministic ordering and the banners of the reference outputs. |
| `.../validate.py` | Row validation against the schema (width, empty, domain, length, integer, duplicate key, comment-looking first field) and cross-table reference integrity (every foreign key of inventory section 3, action-list rules, choice cycles). |
| `.../engine.py` | `generate_tables(project, design, report=None, oam_resolver=None, strict=True)`, `GeneratedTables.write_to(dir)` (atomic per file), `render_inp_descr()`. Refuses with `GenerationBlockedError` when the M1 `ValidationReport.can_generate` is False. |
| `.../errors.py` | `TableIssue(code, severity, table, row, field, value)`, `TableValidationError` (lists *all* blocking issues), `GenerationBlockedError`. |

Read-only use of the M1 adapters: the engine does not call `OcdArticleSource`/`MetatypeArticleSource`. Articles arrive as M1 `OapArticle` identities; `add_articles_by_oam` is a caller-supplied `oam_resolver(fq_class) -> [(man, series, nr)]` so an OCD adapter can feed it later without the engine knowing a source.

## 2. The 22 tables

| # | Table (`oap_*.csv`) | Writer | Status | Golden |
|---|---|---|---|---|
| 1 | version | `write_version` | complete (`1.6`) | L0 all |
| 2 | type | `write_type` | complete; GeneralInfo/PropChangeActions/AttAreas always empty (reference never fills them) | L0 all |
| 3 | article2type | `write_article2type` | complete incl. PVC/Expr variants and OAM expansion | L0 all |
| 4 | metatype2type | `write_metatype2type` | complete | L0 except G01b (see 4) |
| 5 | numtripel | `write_numtripel` | complete; only triples referenced by a symbol display | L0 all |
| 6 | interactor | `write_interactor` | complete | L0 except case 11 (hash ids) |
| 7 | symboldisplay | `write_symboldisplay` | complete incl. 3D direction / angle / X orientation, hidden mode, Expr offsets | L0 all |
| 8 | action | `write_action` | all 11 kinds; DeleteObj and SelectObj have **no golden** | L0 except 11, 17 |
| 9 | actionchoice | `write_actionchoice` | List and Tile; automatic view type from image size | L0 all |
| 10 | actionlist | `write_actionlist` | complete incl. nested lists | L0 all |
| 11 | propchange | `write_propchange` | complete | L0 all |
| 12 | propedit2 | `write_propedit2` | complete | L0 all |
| 13 | propeditprops | `write_propeditprops` | complete | L0 all |
| 14 | propeditclasses | `write_propeditclasses` | complete | L0 all |
| 15 | dimchange | `write_dimchange` | complete; Separate/ThirdDim kept empty like the reference | L0 all |
| 16 | createobj | `write_createobj` | Explicit + DataDefined (golden); mode `Self` implemented from the spec, **no golden** | L0 all |
| 17 | methodcall | `write_methodcall` | Instance + Class | L0 except case 11 |
| 18 | message | `write_message` | Text + Method | L0 (case 17 not compared, see 4) |
| 19 | extmedia | `write_extmedia` | YouTube; PIM accepted by the domain check but **no golden** (spec: not yet supported) | L0 all |
| 20 | object | `write_object` | built-ins always, MethodCall objects | L0 all |
| 21 | text | `write_text` | per-language modes, `__unused__`, id padding | L0 all |
| 22 | image | `write_image` | dpr 1/2, default + language sets, custom size | L0 all |

`oap.inp_descr` is generated from the schema (our own text); it is semantically equal to the reference (tokens of the active table blocks) — the reference file additionally contains commented-out AttachArea / AttAreaMatch / PropEdit blocks, which we do not write.

## 3. Source → output mapping

| Output | From |
|---|---|
| `Type` | `OapProject.types` (`OAP_<name>`), interactor list from `OapDesign.type_interactors` (user order kept) |
| `Article2Type` | OCD `OapArticle` bindings: `(manufacturer, series, article_nr, var_type, variant, type)`; plus `OapType.oam_classes` expanded by `oam_resolver` |
| `Metatype2Type` | METATYPE bindings: `(manufacturer, series, metatype_id, var_type, variant, type)` |
| `Interactor`, `SymbolDisplay`, `NumTripel` | `OapDesign.interactors` (every registered interactor is written, also when no type uses it, as the reference does), their symbol displays and referenced triples |
| `Action` and parameter tables | `OapDesign.actions` + `propchanges`, `propedits`, `createobjs`, `dimchanges`, `choices`, `methodcalls`, `messages`, `extmedia` |
| `Object` | built-ins `OB_parent/self/top` + `OapDesign.objects` |
| `Text`, `Image` | `OapDesign.texts` / `images`, languages from `OapProject.languages` plus `OapDesign.extra_languages`, update mode per language, previous `oap_text.csv` as `existing_text_rows` |

Ordering rules (all pinned by golden unless marked): ASCII sort by id for Type, NumTripel, Interactor (inside type/size groups), Action (by action type, then PropChange by property / MethodCall by basename and method), ActionChoice, ActionList (by list, positions in list order), PropChange, PropEdit2/Props/Classes, CreateObj, Object, Text (by language, `""` first, then id); insertion order for lists, DimChange entries, PropEditProps, Image rows within a (language, dpr) group; Article2Type/Metatype2Type stable sort by (type, article id), OAM expansion before explicit bindings (one data point, G02a).

## 4. Golden comparison

Local only (`OAP_GOLDEN_DIR`, tests skip when unset). **29 cases**: the 21 base runs and 8 gap runs (G01a, G01b, G02a, G03, G04 ×3, G05h). 22 tables each, compared at L0 (bytes) and L1 (rows). Result: **L1 identical for all 637 compared tables** (29 × 22 = 638; the `message` table of case 17 is not compared, see below); L0 byte-identical except:

| Difference | Cause | Treatment |
|---|---|---|
| case 11: `interactor`, `action`, `methodcall` | the 16-hex suffix of ids of method calls with a nested `methodCall(...)` argument (`neighbor__3b18eb22f67ff760`). The reference hash function is **not reproducible** (tried md5/sha1/sha2/sha3/blake2 over many argument spellings). We use sha256 of the argument string, 16 hex. | L1 compared after a substring rename golden→ours built from the same function. **Unresolved:** ids cannot be byte-identical to the reference for nested calls. They are stable and collision-checked. |
| case 17: `action`, `message` | golden has `MSG_myMsg` and `MSG_MyMsg` (case-only difference). M1 decision D5 refuses it. | the second message is created as `myMsg2`; expected rows renamed; `message` not compared (banner/sort follow the case-only ids). |
| G01b: `metatype2type` | golden has `None`, `PVC` and `Expr` rows for one metatype; M1 blocks Expr + PVC for one article (`OAP-VAR-MIX`, D4). | the Expr row is dropped from the expected side; test case has None + PVC. |
| case 10, G02a: no byte difference, but the engine reports an error where the reference ran | 10: `PropEdit2` not last in `IA_EditAttach` (tool printed a message, exit 0). G02a: the same OAM class in two types repeats every article key. | generated with `strict=False`; the test asserts the exact expected issue code (`OAP-IA-PROPEDIT-LAST`, `OAP-KEY-DUP`) and L0/L1 equality of the data. |

Gap and negative cases **not** reproduced as table comparisons, with the reason:

| Case | Reason |
|---|---|
| G02b, G02c | `NoArticlesError` in the tool; engine equivalent: `OAP-OAM-EMPTY` (tested). |
| G04 no_languages | tool fails ("no language section"); engine: `OAP-LANG-NONE` (tested). |
| G05a, G05b, G05e | duplicate names; tool fails, engine: `DesignError` / `OAP-ID-DUP` (tested). |
| G05c, G05d_* | case-only differences and illegal characters (`My IA`, `Größe`, `;`, `"`, `/`, tab); the tool writes them, M1 decisions D1/D5 refuse with a suggestion (tested). The quoting of `;` and `"` is tested through the serialiser. The double-encoded umlaut is a tool defect and is not reproduced. |
| G05f, G05g | same article in two types / twice: M1 `OAP-KEY-DUP`. |
| G05i | OCD + metatype overlap: M1 `OAP-SRC-OVERLAP`. |
| N01–N10, N17, N18, N21 | behaviour table in `test_tables_validation.py`. |
| N11–N16, N19, N20 | configuration-file / file-system / source-lookup errors of the Python-config workflow; there is no such input in the engine (image files: `required_images`). |

## 5. Known limits and open points

1. **Nested method-call hash** (above): not reproducible.
2. **Interactor group order** is pinned only as `Add < Edit < Attention` (cases 07, 10); the remaining symbol types follow the specification list with `Attention` last. Order never changes semantics.
3. **Message table layout** has one data point (a banner per row, case 17), compared in L1 only.
4. **PropEditClasses has no banner** while PropEditProps has one per id (one data point each).
5. **No golden** for: `SelectObj`, `DeleteObj`, `CreateObj` mode `Self`, `ExtMedia` PIM and `Language`, `PosRotMode` other than `DataDefined` (spec 1.6.1 lists only this one), the symbol-type groups other than those seen, `make_3d` directions other than Front/Rear/Top and orientation other than X (`DesignError` for unknown ones instead of invented vectors), method-call argument characters other than `@` in ids (`_<hex>` rule, unverified), attach areas (never written by the reference).
6. **Image PNG files** are not produced; `GeneratedTables.required_images` lists them (path, id, language, dpr, size) for a later image step.
7. **Text policy** for rows of a previous `oap_text.csv` with a language that is not configured: dropped with `OAP-TEXT-LANG-DROPPED` (no golden).
8. **Stricter than the reference** (deliberate): interactor without action, two interactive actions, `PropEdit2` not last, Message on non-Attention, DimChange not alone or on a non-DimChange symbol, empty choice list, dangling references, duplicate keys.
9. Not done from the M2 task list in the handover: `ArticleSource.properties()` / `oam_class_articles()` and fingerprint extension (`OAP-PROP-PARTIAL`) — outside the CSV engine; the OAM hook is the `oam_resolver` callable.
10. `ebmkdb` / ebase build: out of scope, no adapter.
