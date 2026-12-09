# Class Creation MDB export — specification review, real-MDB validation and implementation proposal

Status: **investigation and proposal only — awaiting approval.** No application code, MDB schema, original MDB or the existing specification was modified. Nothing was committed, pushed or imported into ProductStudio/pCon.
Date: 2026-12-08. Companion to `Class_Creation_MDB_Export_Specification.md` (unchanged; referred to as "the Spec").

**Evidence labels** (used on every conclusion): **[MDB]** verified from MDB data · **[Code]** verified from code · **[Vendor]** stated in the installed pCon.creator help (`C:\Program Files\EasternGraphics\pCon.creator\help\en\*.chm`, read only) · **[App]** observed in the running application · **[Rec]** recommendation · **[?]** unresolved.
No [App] evidence exists: the Workbench UI and pCon.creator were not driven.

**Terminology note.** The request numbers decisions D1–D4 differently from the Spec. Mapping used here: request-D1 = Spec **D1** (period); request-D2 = Spec **D4** (zero-value properties); request-D3 = Spec **D3** (`#`); request-D4 = Spec **Q8** (ID allocation). Spec **D2** (`PropDigits`) is not in the request's four but is kept and answered as Spec Q2. Spec labels are preserved throughout.

---

## 1. Executive summary

* The Spec's core structure is **confirmed** against a much larger real workspace (`Ratio_Rebuild`: 3 packages, 87 classes, 516 properties, 9,798 values). Schema is identical to all earlier MDBs (52 FKs). [MDB]
* **Four Spec statements must be corrected** (§17): (a) `StatusInfoID` *is* used in real data (and is ProductStudio's transaction status, §9 Q10); (b) property type is not always `C` and `Obligatory` is not always `True`; (c) "every CodeScheme token resolves / scheme classes equal linked classes" holds only in curated MDBs, not in legacy ProductStudio-authored data; (d) the "no configuration property is value-less" invariant holds for ProductStudio-authored data but is *broken only by tool-written rows*.
* **Decisions recommended** (details §10):
  * **D1 – restrict class names, do not widen the token grammar.** Vendor help requires class names to be valid OFML identifiers; 0 of 87 real class names contain `.`; the token generator is correct and the *parser* truncates. Repair of the live Ratio MDB: yes, but as a separate, approved task.
  * **D4 (zero-value) – rules by scope/type, not one rule.** Value-less `R`/`RG` properties are legitimate; a value-less `C` property is a **blocking** error, with the Dalby convention (identity attributes as Graphic scope) as the remedy.
  * **D3 – strip `#` once, at the single code-resolution point.** It is a deprecated fabric flag in source data; production holds the same fabrics without it; collisions: none found.
  * **Q8 (IDs) – keep `max+1` within one MDB; do not claim cross-database safety.** ProductStudio behaviour on import is **unproven**; a controlled experiment is specified (§13) and needs your approval.
* **New findings from Ratio_Rebuild** (not in the Spec): tool-written package 246 has CodeScheme bodies naming other articles' classes and non-existent classes (84 unresolved tokens), `PropObligatory = False` on all 84 properties, and `PropDigits` equal to the property-name length for value-less properties. Cause is **unproven** (current code does not reproduce the bad bodies, §8 D5/D6).
* **Checkbox**: confirmed defect — the UI promises "include it in MDB export", only the full export honours it, and Text/Relations exporters do not either (§11).
* A **preflight layer** is proposed (§12) that would have caught D1–D6 before any write; 11 blocking rules, 7 warnings, 3 info.

---

## 2. Repository and working-tree status (as found, and re-checked at the end)

| Item | Value |
|---|---|
| Branch | `feature/import-compare-dependency-analysis` |
| HEAD | `fc40f66e47004518e3dee6b42cab78a2a574c2af` — "Remove obsolete Import Compare tab navigation" |
| Working tree | one untracked file: `docs/03_Workflows/Class_Creation_MDB_Export_Specification.md` |
| Spec file | untracked, 368 lines, SHA-256 `3e2776b5c898e8f225b2307db1a1f6a59c0b3e90165b298a5f33b122bde0db35`; not edited, not committed |
| Other uncommitted changes | none before this task; this task adds one more untracked file: this report |
| Remote | `origin https://github.com/shivakumarji89/PDM-to-PCon-integration.git`; nothing fetched/pushed |

I read the whole Spec (including §0–§10). It is preserved as written; where it is contradicted, §17 lists the correction rather than editing it.

---

## 3. MDB files inspected and why

Primary location `…\WS\Tables\Tables\Ratio_Rebuild`:

| File | Size | Classification | Used for |
|---|---|---|---|
| `pcr_data_com_ocd.mdb` | 109 MB | **Reference + mixed**: packages 242 (`ratio_rebuild`) and 243 (`ratio_rebuild_full`) are ProductStudio-authored; package **246 (`ratiodesks`) was written by this tool** (its 12 classes `RY3XB_ATTRIBUTE…RYCX6_OPTION` match `ratio.mkproj`) | primary evidence; tool vs vendor-authored rows are separable **by package** |
| `pcr_data_typ_cls.mdb` | 1.5 MB | classification DB (different schema) | inspected only, not relevant to Class Creation |
| `pcr_data_geo_odb.mdb` | 13 MB | ODB geometry DB | not relevant |
| `pcr_workspace.mdb` | 0.2 MB | workspace metadata (`USys_Format` only) | not relevant |
| `_dbupgrade_backup\*.zip` | – | ProductStudio's automatic pre-upgrade backups 2019→2026 | **ID-stability evidence** (§10 Q8); extracted to scratch: 4.2.0 (2019), 4.3.4 (2025), 4.3.4 (2026-11-25) |
| `users\*.ini` | – | ProductStudio user settings | `LastImportType=XOCD` (import path evidence) |

Authoritativeness was **not** assumed: `Ratio_Rebuild` is not uniformly authoritative. Package 242/243 = vendor-authored; 246 = tool-written (also the only package with `StatusInfoID` NULL and `Obligatory=False`).

Other MDBs reused from the earlier investigation (all copies in scratchpad): Dalby (package 375), Lino (374), N1 template, live Ratio copy, and three scratch exports (`seating`, `caper`, `ali`). Dalby/Lino/N1 are the "curated known-good" set: clean, small, and complete; `Ratio_Rebuild` adds scale, multi-package and legacy history.

**Safety record.** Original `Ratio_Rebuild` MDBs: SHA-256 before/after identical (4 files). Dalby/Lino: identical. All reads/experiments used copies under `C:\Users\siaoca\AppData\Local\Temp\claude\s\873719985349\scratchpad\` (`rr\`, `bk\`, `mdb\`). The live `…\Tables\Ratio` MDB was copied only (a `.ldb` lock exists: it is open in ProductStudio).

---

## 4. Verified table and relationship findings

| Finding | Evidence | Consistent across MDBs? |
|---|---|---|
| Same schema: 63 tables incl. system, 52 FKs, 51 PKs; only extra tables are `Plakfouten` (ali) and `Paste Errors` (Ratio_Rebuild, 17 unnamed fields) | ADO schema diff vs `ali`: FK diff = ∅ | yes, all 9 MDBs |
| Declared FKs cover only Package→{Class,Article,CodeScheme,Text,RelObj}, Class→Property, Property→PropValue, Article→ArticleClass | `adSchemaForeignKeys` | yes |
| Undeclared refs are orphan-free for `ArticleClass.ClassID`, `Article.CodeSchemeID`, all `TextID`, `RelObjID` | orphan sweeps (10 queries) | **yes: 0 orphans in Ratio_Rebuild (all 3 packages), Dalby, Lino, N1, seating, caper, ali** |
| **IDs are global to the table, not per package**: Class IDs 8088–8181 span packages 242 (8088–8163), 243 (8124–8159), 246 (8170–8181) | Ratio_Rebuild `tCOMd_Class` | new (multi-package) |
| Multi-package DB is legal: names are unique **per package** (`ArticleClass`, `Property` unique on class) – same class name `RATIO_OPT` exists in 242 and 243 | indexes + data | new |
| `StatusInfoID` **is populated**: class 36, ArticleClass 78, Property 218, PropValue 4,720, Article 17, CodeScheme 82 rows in Ratio_Rebuild (package 243 all = 2 "Appended"; 10 ArticleClass rows for `RY3XB_NEW` = 5 "Deleted"); NULL in Dalby, Lino, N1, seating, caper, ali and in tool package 246 | `rr_q1.py` | **no — contradicts Spec §5.4** |
| CodeScheme body elements are exactly: `@` (1,163), `Class:Property` (1,084), blank-space separator (811), a few literals (`.` ×12) and 2 table-call/expression elements | element census, 3,072 elements | Ratio_Rebuild |
| Vendor grammar [Vendor]: `@`=next base-article char, `<Class>:<Property>` fully qualified, "any character" printed literally, `TABLE …` calls | `frmcodescheme_userdefined.htm` | – |
| Token resolution: Dalby/Lino/N1/ali 0 unresolved. Ratio_Rebuild **107 unresolved**: 12 in vendor packages 242/243 (`RATIO_RECT_SCREEN_HF:*`, 1 `RISER:Wire_Management_Finish`) and **84 in tool package 246** + 11 in 243 | `tokens.py`, element census | **no — contradicts Spec Q3 as a universal invariant** |
| Scheme classes ⊆ article's linked classes: holds for Dalby (26/26), Lino (3/3), N1 (4/4), 242 (38/46); **fails** for 8 articles in 242, 16 in 243 (legacy) and **6/6 in tool package 246** | subset check | partially (see Spec Q4 correction) |
| Authoring conventions: property positions step 10 from 100; ArticleClass order 100,110,120…(up to 210, up to 12 classes per article); `PropValue.OpFrom=EQ` for 9,798/9,798; `PropEAPos=0`, `PrintCode='0'`; no `PropValue` date/filter columns used | queries | yes |
| Duplicate `(PropertyID, PropValPosition)`: 0 | query | yes |
| `tCOMd_ArtBase` populated: Ratio_Rebuild 362, Dalby 26, N1 4 | counts | yes (Spec G3) |
| Max value-code length 8 (Ratio_Rebuild, Lino, Dalby); `PropDigits ≥ max(len(code))` for **all 516 + 15 + 12 + 17 + … properties** | `digits_lt` = 0 everywhere | yes |
| `#` in `PropValue.PropValueFrom`: 0 of 9,798 (Ratio_Rebuild), 0 of 6,774 in the earlier six MDBs | `InStr` queries | yes |
| Property types in use: `C` (all but 20), **`N` (20 rows, `DecDigits=0`, values e.g. `800`, `1200`)**; scopes `C` (395), `R` (9), `RG` (112) | `scopes` query | new — Spec said 100 % `C` |
| `PropObligatory`: `True` for **all 432 rows in packages 242/243**; `False` for **all 84 rows in tool package 246** | `obl`, `p246` | contradicts Spec "always True" |
| `PropValIsDefault = True`: 75 in each of 242 and 243 (150 total); 0 in 246 | `dflt` | confirms Spec G1 |

---

## 5. Table-by-table export mapping

The Spec §3.1 mapping remains valid. Additions/changes from this review:

| Table.column | Spec statement | Review result |
|---|---|---|
| `tCOMd_Class.com_ClassName` | ≤ 50, unique per package | **plus [Vendor]: must be a valid OFML identifier.** Real class names are descriptive and *not derived from article codes* (`RATIO_RECT_SCREEN`, `PLC`, `DESK`) in 242/243, and base-code-derived in 246. 0 of 87 contain `.`, space or `-`. |
| `tCOMd_Property.com_PropTypeCode` | always `C` | `C`/`N`; vendor types: character, number, length, text. Exporter maps `assignment.type[:1]` → `C/N/L/T`. |
| `tCOMd_Property.com_PropScopeCode` | `C`,`R`,`RG`,`RV` | [Vendor] meaning: **C**onfiguration (visible+configurable), **R**elation (invisible, usable in relations), **RG** Graphic (R + accessible from ODB), **RV** Display (visible, disabled). Exporter emits only `C`/`RG`. |
| `tCOMd_Property.com_PropObligatory` | always `True` | `True` in vendor data; vendor default is True; **False** means optional (a virtual "not specified" value appears at runtime) [Vendor]. Tool-written package 246 = all `False`. |
| `tCOMd_Property.com_PropDigits` | `max PDM code length` else `len(name)` | [Code] unchanged. [MDB] 4 value-less tool properties in 246 carry `Digits = len(name)` (11, 13, 15, 16) — the fallback is visible in real data. |
| `tCOMd_PropValue.com_PropValueFrom` | non-empty, ≤30 | [Vendor] additionally: character-type values **must not contain spaces**; `VOID` is reserved. |
| `tCOMd_PropValue.com_PropValIsDefault` | always `False` | [Vendor]: default = "suggestion value"; without one **the first value is auto-selected for obligatory properties**. Therefore value order is semantically significant. |
| `tCOMd_ArticleClass.com_TextID` | NULL, gap G2 | [Vendor]: the text block is the group heading in the runtime property editor ("Features", "Finishes"); 27 `propclass` texts exist in Ratio_Rebuild. |
| `tCOMd_CodeScheme.com_CodeSchemeBody` | – | [Vendor] positions in the body define the digits of the final article number — a wrong or extra token shifts every later digit. |
| `*.com_StatusInfoID` | NULL everywhere | [Vendor]/[MDB]: ProductStudio **transaction status** (see Q10). New tool rows leave NULL (matches 246). |

---

## 6. Required-versus-optional field findings

The Spec §4 matrix stands (engine probes were run on a scratch copy of Dalby and not repeated). Additional verified facts for the matrix:

* `com_PropObligatory`, `com_PropTypeCode`, `com_PropScopeCode` are NOT NULL **with engine defaults** (`True`, `C`, `C`) — so the exporter *can* omit them; copying them from a "prototype" row (current behaviour) makes them depend on whichever row the MDB returns first (§7, D6). [Code+MDB]
* Prototype row = `SELECT TOP 1 * FROM [table]` with **no ORDER BY**, per table, captured once per session. [Code: `mdb_export_session_service.py:118,307`]
* Required-by-vendor but not by engine: class name/property name = OFML identifier; character value without spaces and ≠ `VOID`; `Digits ≥ longest value`. [Vendor / MDB invariant]

---

## 7. Existing exporter behaviour (traced)

### 7.1 Two different export models [Code]

| Aspect | **Full export** (`OcdExportService.export`) | **Incremental** (`ClassCreationMdbExportService`, `PropertiesValuesMdbExportService`) |
|---|---|---|
| Target | a **new** MDB: template copied to a temp file, populated, moved into place only after transactional write + count check; existing file replaced only with `overwrite=True` | the **session MDB in place** (the workspace MDB ProductStudio opens) |
| Selection | all engineering classes **minus** properties whose checkbox is off (`_mdb_export_classes`) | Articles-page Export column → `classes_for_article` + `build_class_creation_scope`; **checkbox ignored** |
| IDs | sequential `1..N` per table (fresh MDB) | `max(column over whole table)+1` per insert batch |
| Class/Property/Value natural key | none (empty target) | `(PackageID,name)`, `(ClassID,name)`, `(PropertyID,code)`, case-insensitive; existing rows reused |
| Existing rows | template example rows cleared | **never updated or deleted**; only missing rows inserted, CodeScheme bodies extended or cloned (`_CS<8hex>`, 30-char limit) |
| Value codes | `_value_code_map` → `#` stripped; first-seen dedupe via `collapse_duplicate_values` | `class_value_code` (genuine PDM order code wins) → **`#` kept** on the primary path |
| `T`-type properties | values skipped | **values written** (no `T` skip) |
| Property position | `100 + list-index*10` | `100 + placement*10` |
| Text/Relation links | computed in the same build | reused only on a unique natural-key match, else NULL (owned by Text/Relations workflows) |
| Transaction | one ADODB transaction, rollback on first failure | one ADODB transaction per workflow (`BeginTrans`/`CommitTrans`/`RollbackTrans` in `mdb_bridge.ps1:59,209-210`); partial failure leaves the MDB unchanged (verified earlier by the real-ACE harness) |
| Preview | review object | `dry_run=True` returns counts only — **cannot detect NOT NULL or length violations** (documented defect history) |
| Legacy/unknown workspace | – | refused unless the workspace type is confirmed (`legacy_session_error`) |

Callers: UI `maintenance_source_tabs.py` (Properties & Values: preview then write, selection from `selected_export_article_ids()`), `WorkflowMdbExportService`, `scripts/validate_real_mdb_incremental.py`.

### 7.2 Specific questions asked

* **How properties/values are selected**: classes per article from `classes_for_article` (prefix by base code / range / article set); properties filtered to `scope.property_ids` (Attribute classes) / `scope.option_ids` (Option classes), Visual classes unfiltered; values = `ClassValue` list, else PDM/option values, then restricted to `scope.*_value_ids`. An in-scope property with no mapping exports zero values (never widened). [Code]
* **Case-insensitive uniqueness**: all lookups use `casefold`; the engine enforces the same (§4 experiments) — consistent. [Code+MDB]
* **Duplicate handling**: duplicate class names in the MDB → links skipped with a warning; duplicate `(class,prop)` → hard error; duplicate value code per property → deduped by `casefold` **before** insert. [Code]
* **Full vs incremental consistent?** **No** — five differences in the table above (checkbox, `#`, `T` skip, position source, ID model). [Code]
* Tests present: `test_class_creation_mdb_export_service.py` (4), `test_properties_values_mdb_export_service.py` (4), `test_class_creation_scheme_clone.py`, `test_class_configuration_preservation.py` (checkbox, **full export only**), `test_legacy_session_confirmation.py`. None covers: `.` in class names, `#`, digits ≥ code length, zero-value C properties, checkbox in incremental, token/body consistency.

---

## 8. Confirmed defects

| ID | Defect | Evidence class | Where |
|---|---|---|---|
| **D1** | `.` in a class name loses its prefix in the CodeScheme body. **Reproduced in current code**: `_code_schemes` correctly emits `RYSCRMDL._ATTRIBUTE:Width`; `_TOKEN.findall` (`[A-Za-z0-9_]+:[A-Za-z0-9_]+`) in `_plan_code_schemes`/`_extend_body` then cuts it to `_ATTRIBUTE:Width`. | [Code] repro (`cs_repro.py`) + [MDB] live Ratio article `RYSCRMDL.` | live Ratio MDB only; 0 occurrences in Ratio_Rebuild, Dalby, Lino, N1 |
| **D2** | `PropDigits` smaller than the longest exported code (6 properties in `ratio.mkproj`; e.g. `Access detail (A)`: width 2, codes `N,A,FN,FA`, PDM digits 1). Production invariant holds for 516+ properties. | [Code]+[MDB] | exporter; Ratio_Rebuild 246 shows the `len(name)` fallback |
| **D3** | `#` codes written verbatim by Properties & Values: 17 PDM values × 3 option classes = 51 in `ratio.mkproj` (17 also in `frameless screen.mkproj`) | [Code]+[MDB] | PV primary path only |
| **D4** | Configuration property exported with zero values: 16 in `ratio.mkproj` (e.g. `Type` whose only value `Ratio Screens` has no code). In Ratio_Rebuild the 4 zero-value `C` properties (`Desk_Type_B`, `Control_Box_B`, `Control_Switch_B`, `Access_Detail_B`) are all in tool package 246; vendor packages: zero-value are only `R` (9) and `RG` (4). | [MDB]+[Code] | exporter |
| **D5 (new)** | Tool package 246: each of the 6 CodeScheme bodies contains the class tokens of **all six** articles (e.g. `RY3XS` scheme names `RY3XB_ATTRIBUTE:…`) **plus** 10 `Desks_ATTRIBUTE:*` and 4 `Desks_OPTION:*` tokens for a class that does not exist (6×14 = 84 unresolved). Current code builds a clean per-base body (reproduced for `RY3XS`: only `RY3XS_ATTRIBUTE`/`RY3XS_OPTION`). Cause: **[?]** earlier code version or earlier engineering class names (`Desks_*`) accumulated by the append-only body extension (`_extend_body` never removes tokens). | [MDB] defect; cause **unresolved** | Ratio_Rebuild 246 |
| **D6 (new)** | Tool package 246: `PropObligatory = False` on all 84 properties, vendor rows all `True`. Mechanism available in code: inserted rows start from `session.prototypes` (first row of the table, unordered) and only a subset of columns is overridden, so `Obligatory/AddValues/Restrictable/MultiOption/PrintCode/EAPos/StatusInfoID` leak from whichever row came first. Whether that happened here is **[?]** — at attach time the first row in this MDB has `Obligatory=True`. | [MDB] fact, [Code] mechanism, cause unproven | exporter / session |
| **D7 (new)** | Incremental PV writes values for `T` (text) properties; full export skips them. [Vendor]: text properties have no value list. | [Code]+[Vendor] | exporter |
| **D8** | Checkbox ignored by incremental export (§11) | [Code] | exporter + Text + Relations |

None of D5/D6 were reproduced with the current code; they are defects **in the MDB as found**, with unproven cause.

---

## 9. Answers to all 11 open questions

Format per question: Spec position → MDB evidence → code evidence → recommendation → risk if wrong → approval needed.

**Q1 (Spec D1) — forbid `.`/special characters or extend the token grammar? Repair live Ratio?**
Spec: undecided. MDB: 0/87 class names with `.`; 124 *article* codes and 99 scheme names contain `.` (`RY3WTUN._NEW`, `ARTICLE_TRAY`) — `.` belongs to article codes only; live Ratio class `RYSCRMDL._ATTRIBUTE` is the single `.` class and its body is broken. Vendor: class name must be a valid OFML identifier; KeyValueList code scheme formats `<Class>.<Property>=<Value>` so `.` in a class name is ambiguous there too. Code: generator correct, parser truncates (D1). **Rec: restrict** (sanitise the class token derived from the base code; preflight P1 blocking), and replace regex `findall` with comma-split element validation so truncation can never be silent. Repair live Ratio separately. Risk: widening grammar creates classes ProductStudio may reject and breaks KeyValueList; restricting renames existing class names and can collide (`RYSCRMDL.` vs `RYSCRMDL`). **Approval: yes.**

**Q2 (Spec D2) — `Digits = max(width, longest code)` acceptable?**
Spec: assumed. MDB: `PropDigits ≥ longest code` for every property in every MDB (0 violations over ≥ 600 properties); `PLC` 10 vs 8, `Fabric_Colour` 6 vs 5 — Digits is allowed to exceed. [Vendor] `#tot` = "maximum length of a property value". Code: derived from PDM codes only. **Rec:** `Digits = max(assignment.width, max exported code length, 1)` computed from the final normalised codes; check P4 blocking if violated. Risk: too small → pCon rejects values (not tested in pCon); too large → none observed. **Approval: yes** (changes written values).

**Q3 (Spec D3) — is `#` ever meaningful?**
Spec: unconfirmed. MDB: 0/9,798 + 0/6,774 values contain `#`; Lino holds `1FD`,`1HA`,`1RV`,`4SC` — the fabrics that appear as `1FD#`… in PDM — with text `Field 1FD - 1FD`. Source: 17 PDM option values, all trailing `#`, all `Fabric type`. Code comment (`engineering_relation_service.py:609`): "`#` marks a deprecated non-standard fabric flag". Vendor: `#` is the default VarCode separator in the ValueList scheme (`C2080TK#L7…`). Strip sites: `xocd_export_service` ×2, `engineering_relation_service` ×3, `engineering_text_service` ×2, `engineering_value_table_service`, `exported_value_codes`; PV does not on the primary path. **Rec:** one `normalize_value_code()` (strip, remove `#`) applied inside the code-resolution function used by PV, Text, Relations, Value tables and full export; preflight P3. Risk: a flagged and unflagged fabric collapse to one code (0 collisions in 4 projects checked). **Approval: yes.**

**Q4 (Spec D4) — block, warn or allow zero-value `C` properties?**
Spec: undecided. MDB: zero-value properties — vendor 242/243: 9 `R`, 4 `RG`; Dalby 4 `RG` (identity attributes `Series`, `TTSH`, `TTSZ`, `Table_type`, RelObj NULL); seating/caper `R`; **C-scope: only the 4 tool-written ones**. Vendor: text-type properties have no value list. Code: skipped code-less values leave a `C` property empty. **Rec:** rules by type/scope in §10-D4 — block `C`/`RV` with zero values. Risk: allowing writes a property pCon cannot populate; blocking too widely stops legitimate Graphic/Relation properties. **Approval: yes** (the Dalby-style `RG` conversion for identity attributes is a product decision).

**Q5 (Spec G1) — source for `IsDefault`?**
Spec: no source. MDB: 150 defaults in 242/243, 0 in tool rows; [Vendor] without a default the first value is selected. Code: `ClassValue` has no default field; the OCD engine reads `is_default` for fabric colours (`ocd_engine/fabric.py`), `PropertyValue.selected` exists but is not a documented default. **Rec:** keep writing `False`; never touch existing rows; guarantee the *first value in position order* is the intended runtime default; defer a default field to the separate fabric-default work. Risk: runtime default differs from the vendor-authored one. **Approval: no** (status quo) — **yes** if a default field is wanted.

**Q6 (Spec G3) — should incremental own `tCOMd_ArtBase`?**
Spec: undecided. MDB: ArtBase 362 / 26 / 4 rows; keyed by `ClassName, PropName, PropValue` text (not IDs), e.g. `DALBY_OPT / PLC / SE-NO-DL`. Code: only the full export (`_artbase`) and reverse-engineering read it. **Rec:** out of scope for Class Creation; handle in the Articles/PLC workflow; add a *warning* when selected articles have no ArtBase row. Risk: PLC pin missing in incrementally exported products. **Approval: yes** (scope).

**Q7 (Spec G5) — should the checkbox apply to incremental?**
See §11. **Rec: yes**, at one shared point. Risk: silent drift remains. **Approval: yes.**

**Q8 — ID allocation: does ProductStudio keep or remap IDs?**
Spec: unknown. MDB: IDs retained across ProductStudio DB upgrades (2025 → 2026-11-25 backups → current: class 75/75, property 432/432, value 9,416/9,416 identical IDs, ProductStudio compact/repair 4.3.4→4.3.6 log); IDs are global across packages; package 243 = 36 classes with the same names as 242 but IDs `+36` (fresh sequence) — **circumstantial** evidence that ProductStudio assigns new IDs when it *copies/re-imports a package*, not evidence about MDB-to-MDB import. Code: incremental writes directly into the file ProductStudio opens (no import step); full export builds IDs `1..N` in a new MDB. Vendor: OCD import format uses names/text keys, not database IDs; user ini `LastImportType=XOCD`. **Rec:** `max+1` over the whole table is sufficient inside one MDB; never reuse or renumber; do not claim cross-database safety; run experiment E1 (§13). Risk: if ProductStudio merges two MDBs by ID, two independently grown MDBs collide. **Approval: yes** to run any ProductStudio import.

**Q9 — downstream acceptance.** Spec: unverified. Still **[?]**. pCon.creator **is installed** on this machine (`C:\Program Files\EasternGraphics\pCon.creator`); pCon planner PRO is too. No import was run (not approved). Procedure §13. **Approval: yes.**

**Q10 — StatusInfo.** Spec: "unused, assume compare UI only". **Corrected:** populated in Ratio_Rebuild (2 "Appended" on 4,720 values etc., 5 "Deleted" on 10 ArticleClass rows). [Vendor] `frmstatusinfo`/`transactioncodes`: status definitions label records and map to *transaction/synchronisation* states (Source: Deleted/Changed/Appended/Identical; Destination: New/Changed/Appended/Identical); "functions to synchronize or import data … may remove already applied status". **Rec:** leave NULL on inserted rows (as vendor-created rows without a transaction do); never modify or copy it from the prototype row (D6 mechanism); preflight W-rule: warn if the target table contains status values (row may be mid-transaction). Risk: copying a prototype's status mislabels new rows as "Appended". **Approval: no.**

**Q11 — Ratio mid-flight.** Spec: expected unresolved tokens until Properties & Values runs. Evidence now: live Ratio had 72 unresolved tokens (Class Creation done, PV pending); Ratio_Rebuild package 246 shows the *completed* sequence, including D5/D6. **Rec:** keep the expected-inconsistency window but make it explicit: the post-write validator runs **after PV**, and Class Creation alone must report "properties pending" as info, not error. **Approval: no.**

---

## 10. Recommendations for D1–D4 (request numbering with Spec mapping)

### Request-D1 = Spec D1 — period in class names

* **Grammar [Vendor+MDB]:** body is a comma-separated list; each element is `@`, a separator/literal, or `<Class>:<Property>`; real data uses only `[A-Za-z0-9_]` in classes and properties.
* **Valid in real names?** Class: no (0/87). Property: no. Article codes and scheme *names*: yes (`._NEW`).
* **Widen?** Not recommended: vendor requires OFML identifiers, KeyValueList format collides, and ProductStudio acceptance of `.` is untested.
* **Restrict?** Yes; derive the class token from the base code by removing non-identifier characters, then check uniqueness within the package.
* **Impact on existing MDBs:** none in Ratio_Rebuild/Dalby/Lino/N1; the live Ratio MDB has exactly 2 classes + 1 body to correct. **Downstream:** none seen (Text/Relations rows for that article do not yet exist: 0 properties).
* **Live Ratio repair:** recommended, **separately**, only after approval and with a backup; scope = rename 2 classes (and ArticleClass remains linked by ID), rewrite 1 scheme body. Not done.

### Request-D2 = Spec D4 — zero-value properties

| Scope / type | Evidence | Rule | Severity |
|---|---|---|---|
| `C` (Configuration) type `C`/`N`/`L`, selected for export | 0 in vendor data; 4 only in tool data | must have ≥ 1 exportable value | **Blocking** |
| `RV` (Display) | seating has `RV` with values | same as `C` | Blocking [Rec] |
| `RG` (Graphic) | 4 in Ratio_Rebuild + 4 in Dalby (RelObj often NULL) | allowed | Info |
| `R` (Relation) | 9 + seating 1 + caper 7 (usually with RelObj, e.g. `Code*`) | allowed | Info; Warning if no RelObj |
| any scope, type `T` (text) | [Vendor] no value list | allowed, **and no values may be written** | Blocking if values present |
| `C` property whose only values are code-less display text (e.g. `Type = Ratio Screens`) | Dalby convention: identity attributes are `RG` zero-value | Block; offer "export as Graphic" | Blocking + remedy |

### Request-D3 = Spec D3 — `#`

Policy: `#` is a **source-data flag** (deprecated non-standard fabric), not code content; removing it matches production; implemented once in the code-resolution function and applied before dedupe/digits/text-name. Case-insensitive collision after normalisation is **blocking**. Zero collisions found in `ratio.mkproj`, `project.mkproj`, `tIER.mkproj`, `frameless screen.mkproj`. Existing MDBs: nothing to migrate (0 `#` rows anywhere).

### Request-D4 = Spec Q8 — ID allocation

Keep `max+1` over the whole table, recomputed per run, inside the one session MDB; add preflight duplicate-ID check. Cross-database/ProductStudio re-mapping behaviour **not claimed** — see Q8 and experiment E1.

---

## 11. Incremental export checkbox — separate decision

* **Mechanism [Code]:** UI checkbox (`class_creation_page._on_mdb_export_toggled`, tooltip "Use the checkbox before the name to include it in MDB export.") stores `snapshot.mdb_export_property_overrides[property_id]` (default `True`; persisted in snapshot JSON). Only `OcdExportService._mdb_export_classes` reads it, used at the two full-export build sites (`ocd_export_service.py:642,705`).
* **Incremental path:** `classes_for_article` → properties filtered by article scope only; the Text and Relations exporters do not read the flag either. So an unchecked property still gets Property/PropValue rows, CodeScheme tokens (via `class_objects_by_base`), and text/relations.
* **Confirmed defect?** Yes — contract mismatch with the UI wording and with the full export of the same project. **Legitimate reason for difference?** None found in code or docs.
* **Rec:** both workflows use identical semantics: a property is exported iff (article scope) ∧ (checkbox ≠ False). Apply at **one** shared point (new helper wrapping `classes_for_article`, used by Class Creation, PV, Text, Relations, preflight) — do **not** change `classes_for_article` itself because the Class Creation page uses it for display. Consequence to handle: unchecking a property after it was exported does not remove rows (incremental never deletes); report as Info "previously exported, now excluded".
* **Regression tests:** (1) unchecked property absent from Property, PropValue, CodeScheme body, text and relation selection in incremental; (2) incremental and full select the identical property set for the same snapshot; (3) default (no overrides) unchanged; (4) already-exported excluded property is left untouched and reported; (5) checkbox on a property shared by two classes.

---

## 12. Proposed preflight validation layer

Runs before any write, on the **planned operations plus the current MDB state**, and aborts with zero writes on any blocking error (the dry run already shares the plan). Output: `{blocking:[...], warnings:[...], info:[...]}`.

| # | Check | Severity | Evidence |
|---|---|---|---|
| V1 | Class name is OFML identifier ≤ 50, unique per package case-insensitively | **Blocking** | engine + vendor (D1) |
| V2 | Property name identifier ≤ 50, unique per class case-insensitively | Blocking | engine |
| V3 | Value code: non-empty, ≤ 30, no `#` after normalisation, no spaces (type C), ≠ `VOID`, unique per property case-insensitively **after** normalisation | Blocking | engine + vendor + D3 |
| V4 | `PropDigits ≥ max(len(code))` and ≥ width | Blocking | 0 violations in all MDBs |
| V5 | Zero-value properties per §10-D2 table | Blocking / Info | D4 |
| V6 | CodeScheme tokens: every body element is `@`, separator, literal or a well-formed `Class:Property`; every token's class is a class linked to the article and its property exists or is created in this run | Blocking | D1/D5, vendor grammar |
| V7 | Scheme body adds no token of a class that is not linked to a selected article using that scheme | Blocking | D5 |
| V8 | Dangling references: every written `TextID`/`RelObjID`/`ClassID` exists | Blocking | undeclared FKs |
| V9 | Duplicate IDs among planned rows and against the table | Blocking | PK |
| V10 | `PropInfoPicPrefix` string; NOT NULL columns present | Blocking | engine |
| V11 | Operator is `EQ` only for `C`-type values; non-`EQ` or `OpTo/ValueTo/Raster` present → unsupported | Blocking | 9,798/9,798 `EQ`; exporter writes `EQ` only |
| V12 | Prototype-derived columns (`Obligatory`, `AddValues`, `Restrictable`, `MultiOption`, `PrintCode`, `EAPos`, `StatusInfoID`) differ from engine defaults → set explicitly | Warning | D6 |
| V13 | Target table contains `StatusInfoID` values / transaction marks | Warning | Q10 |
| V14 | Property scope `RV`/`R` requested but exporter can only write `C`/`RG` | Warning | G4 |
| V15 | Selected article has no `tCOMd_ArtBase` row | Warning | Q6 |
| V16 | Excluded-by-checkbox property already present in MDB | Warning | §11 |
| V17 | Ambiguous Text/RelObj natural-key match (link left NULL) | Warning | existing behaviour |
| V18 | PDM values with no code skipped (count) | Warning | D4 |
| V19 | Class Creation done, Properties & Values pending (tokens unresolved) | Info | Q11 |
| V20 | Existing rows reused / counts to insert | Info | – |
| V21 | Full and incremental selection differ for the same project (diagnostic run) | Info | §11 |

**Post-write read-back (on the scratch copy first):** row counts; 8 declared FKs + undeclared references (V8 set) with zero orphans; unique-index sweep; every body token resolves to a Property; `max(len code) ≤ Digits`; no `C` property without values; no `#`; source hash unchanged for dry runs. The harness `scripts/validate_real_mdb_incremental.py` already implements the FK/unique sweep and can host these. **Atomicity:** each workflow already writes in one ADODB transaction; add the preflight as a hard gate in front of it and validate on a scratch copy before the real write.

---

## 13. ProductStudio / pCon validation procedure (not run; needs approval)

**Environment [?]:** pCon.creator (ProductStudio, package `pcr`) is installed locally at `C:\Program Files\EasternGraphics\pCon.creator` (help DB 4.3.x); pCon.planner PRO is installed. I did **not** launch either.

Levels to keep distinct: **(L1) database validity** = Access accepts the rows (tested); **(L2) structural validity** = relationships/invariants of §12 (tested for existing data, not for a new export); **(L3) ProductStudio acceptance** = untested; **(L4) pCon acceptance** = untested.

1. Create an isolated workspace folder (copy of a *small* template, e.g. N1 or `Seating_Template`, never a live workspace). Copy `pcr_*.mdb` + `resource`; keep SVN-free.
2. **E1 — ID experiment.** Write ≥ 3 classes / 5 properties / 12 values with sentinel IDs (e.g. 9,000,001+) via the incremental exporters. Open the copy in ProductStudio, re-save/compact, close; re-read IDs → **retained / remapped / rejected**. Then run a ProductStudio **XOCD export → import into a second blank workspace** and compare IDs (answers the cross-DB question).
3. **E2 — acceptance.** Verify in ProductStudio: classes under the article's *Property classes* tab, property order, text blocks, values, digits behaviour (enter a value of length = Digits and Digits+1), default value selection.
4. **E3 — export.** ProductStudio OCD/XOCD export of the scratch package; inspect `class.csv/property.csv/propvalue.csv/codescheme` for dropped records and warnings.
5. **E4 — pCon.** Load the exported OFML/OCD into pCon.planner on a test machine; configure the article through each exported property; record errors.
6. **E5 — negative cases.** One class with `.`, one `#` code, one zero-value `C` property, in separate copies, to learn what ProductStudio itself tolerates (justifies or relaxes the blocking rules).
7. Record per step: import errors/warnings, dropped rows, ID mapping; re-open the MDB and diff against the pre-import state.

---

## 14. Recommended implementation sequence (not started)

| Phase | Content | Likely files | Reuse |
|---|---|---|---|
| 0 | Approvals (§17); repair of live Ratio kept as a **separate** ticket | – | – |
| 1 | **Single value-code normaliser** and **class-token sanitiser** (D3, D1) | `models/property_value.py` (`class_value_code`), `services/xocd_export_service.py` (`_value_code_map`, `_prop_ident`), `services/engineering/engineering_class_service.py` (`_group_token`) / `class_naming.py`; remove the 8 scattered `.replace("#","")` | existing strip sites become calls |
| 2 | **Checkbox at one point** (§11) | new helper beside `class_creation_selection_service.classes_for_article`; callers in `class_creation_mdb_export_service.py`, `properties_values_mdb_export_service.py`, `text_mdb_export_service.py`, `relation_mdb_export_service.py` | `OcdExportService._mdb_export_classes` logic |
| 3 | **Correct token parsing**, no regex truncation; scheme body never adds tokens for unlinked classes | `class_creation_mdb_export_service.py` (`_TOKEN`, `_extend_body`, `_plan_code_schemes`) | `_code_schemes` unchanged |
| 4 | **Digits, zero-value, `T`-type, explicit column defaults** (D2, D4, D6, D7) | `properties_values_mdb_export_service.py` | `_value_lengths` |
| 5 | **Preflight module** (§12) + dry-run/UI messages | new `services/class_creation_preflight.py`; `ui/widgets/maintenance_source_tabs.py` (show blocking/warnings) | `MDBService.read_schema` for FK discovery, `legacy_session_error`, harness integrity checks |
| 6 | Post-write read-back validator | extend existing read-back in both services | `scripts/validate_real_mdb_incremental.py` |
| 7 | ProductStudio/pCon acceptance (§13) after approval | scripts/docs only | – |

Database compatibility risks: renaming class tokens changes class names in *future* exports only (existing rows untouched); normalising `#` can merge two PDM values; checkbox change reduces rows exported vs today. Migration/repair work that must stay **separate**: live Ratio (D1), tool package 246 in `Ratio_Rebuild` (D5/D6: bodies and `Obligatory`).

---

## 15. Focused regression test plan

Time-boxed per the standing test limits (≤ 60 s focused, ≤ 120 s group); real-ACE tests only where indicated.

| Test | Asserts | Scope |
|---|---|---|
| `test_class_token_sanitiser` | `RYSCRMDL.` → valid class tokens; collision detected | unit |
| `test_code_scheme_token_roundtrip` | generator → parser returns identical tokens for every class name; invalid class name blocks | unit |
| `test_value_code_normaliser_single_path` | PV, Text, Relations, full export produce the same code for `ZMA#`; collision blocks | unit |
| `test_digits_not_smaller_than_codes` | Access detail (A) case (width 2, codes `FN`,`FA`) → digits ≥ 2 | unit |
| `test_zero_value_rules_by_scope` | table of §10-D2 | unit |
| `test_text_type_has_no_values` | `T` property writes zero values | unit |
| `test_checkbox_incremental_and_full_agree` | §11 tests 1–5 | unit |
| `test_prototype_columns_not_leaked` | inserted rows use explicit `Obligatory=True`/`StatusInfoID=NULL` even if prototype differs | unit |
| `test_preflight_blocks_without_writes` | blocking error ⇒ `execute_batch` not called, MDB hash unchanged | unit |
| `test_scheme_never_adds_unlinked_class_tokens` | D5 reproduction with two shared/unshared articles | unit |
| `test_real_mdb_copy_readback` (opt-in) | full workflow on a copy; V8/token/digits read-back | real-ACE |

---

## 16. Risks and unresolved questions

1. **[?] ProductStudio and pCon acceptance** of anything written by the exporters (L3/L4) — untested.
2. **[?] ID behaviour on MDB→MDB import** — only upgrade/copy evidence exists.
3. **[?] Cause of D5/D6** — earlier code version vs state of the MDB; current code does not reproduce D5; D6 mechanism exists but is unproven for this case.
4. **[?]** Whether ProductStudio tolerates `.` in class names (E5).
5. **[?]** Whether `pCon` honours `Digits` strictly on values longer than `Digits` (assumed).
6. The live Ratio MDB is **open in ProductStudio** (`.ldb` present) and changes continuously; findings about it describe the copy taken on 2026-12-08.
7. `ratio.mkproj` on the Desktop was modified at 18:05 today; counts (133 properties, 2,293 values) are for that file state.
8. Class-token sanitising can alter article-code ↔ class-name correspondence relied on by Relations/Text lookups; Phase 1 must be verified against those lookups.

---

## 17. Spec corrections to apply later (not applied; Spec untouched)

1. **§5.4 / Q10:** replace "`StatusInfoID` non-NULL count is 0 in all MDBs / assumed only used by ProductStudio's compare UI" with the Ratio_Rebuild evidence and vendor definition (transaction status).
2. **§3.1 and §4:** `PropTypeCode` includes `N` (20 rows) and vendor `L`/`T`; `PropObligatory` is `False` for optional properties; scope code meanings; add vendor facts (OFML identifier, no spaces, `VOID`, `Digits` = max length).
3. **§6.3 Q3/Q4:** the "all tokens resolve / scheme classes = linked classes" invariants hold in curated MDBs only; legacy vendor packages have 12 dangling tokens and 24 articles whose scheme names an unlinked class; tool package 246: 84 and 6.
4. **§5.3:** C-scope zero-value statement: true for vendor-authored data (0), false for tool package 246 (4).
5. **§1:** add Ratio_Rebuild (3 packages, 9,798 values) and its backups to the evidence table; IDs are global across packages.
6. **Add defects D5–D8** (§8) and the full-vs-incremental difference table (§7.1).
7. **§9:** record the answers and approvals in §18 below.

---

## 18. Final approval checklist

| # | Decision | Recommended | Approve? |
|---|---|---|---|
| 1 | D1: restrict class names (sanitise token), do not widen grammar | restrict | ☐ |
| 2 | D1: live Ratio repair as a separate, backed-up task | yes, later | ☐ |
| 3 | Spec D2: `Digits = max(width, longest normalised code)` | yes | ☐ |
| 4 | D3: strip `#` once at the code-resolution point; collisions block | yes | ☐ |
| 5 | D4: zero-value rules by scope/type; `C` blocks; Dalby-style `RG` remedy | yes | ☐ |
| 6 | Q5: keep `IsDefault=False`; no default field now | yes | ☐ |
| 7 | Q6: ArtBase stays out of Class Creation; warn only | yes | ☐ |
| 8 | Q7/§11: checkbox applies to incremental, Text, Relations at one shared point | yes | ☐ |
| 9 | Q8: keep `max+1` in-MDB; run experiment E1 before claiming more | yes | ☐ |
| 10 | Q9/§13: permission to run ProductStudio/pCon import experiments E1–E5 on isolated copies | needed | ☐ |
| 11 | Q10: leave `StatusInfoID` NULL on inserts | yes | ☐ |
| 12 | Q11: validate after PV; Class Creation alone reports "pending" | yes | ☐ |
| 13 | D7: `T` properties write no values | yes | ☐ |
| 14 | D6: write column defaults explicitly instead of copying the prototype row | yes | ☐ |
| 15 | D5/D6: investigate/repair package 246 in `Ratio_Rebuild` as a separate task | later | ☐ |
| 16 | Phased plan §14 | yes | ☐ |
| 17 | Spec corrections §17 and committing the Spec/this report | on request | ☐ |
