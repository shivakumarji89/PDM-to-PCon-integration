# Class Creation → MDB export: investigation and specification

Status: **investigation only, for review before any implementation.** No application code, MDB schema or source MDB was changed.
Branch: `feature/import-compare-dependency-analysis`. Date: 2026-12-08.

Legend used for every claim below:

* **[V]** verified against real MDB data or by executing against an MDB copy.
* **[C]** read from application code, not independently exercised.
* **[R]** recommendation / assumption — needs an owner decision.

---

## 0. Headline findings (read this first)

1. **Class Creation → MDB export already exists** as incremental workflows, not as a missing feature [C]:
   `ClassCreationMdbExportService` (Class, ArticleClass, CodeScheme body) and `PropertiesValuesMdbExportService` (Property, PropValue), followed by Text and Relations. The full-rebuild path is `OcdExportService._classes/_properties/_property_values/_article_classes`. This document is therefore a **specification and audit of those writers against real MDB evidence**, not a design from scratch.
2. The schema's *declared* foreign keys cover only 3 of the relationships Class Creation depends on. The rest (ArticleClass→Class, Article→CodeScheme, every `TextID` / `RelObjID`, CodeScheme body tokens) are **not enforced by the engine** [V] and are enforced only by the exporter. The spec therefore needs explicit application-level validation (§6).
3. **Four defects/risks were found by running the exporter logic on real project data** (details §7):
   * **D1 – class names containing `.` produce broken CodeScheme tokens.** Already present in the live Ratio MDB (`RYSCRMDL.`). [V]
   * **D2 – `com_PropDigits` can be smaller than the longest exported value code** (6 properties in the Ratio project). Real MDBs never have this. [V]
   * **D3 – value codes ending in `#` are written verbatim by Properties & Values** (51 values in Ratio), while the full export, Text and Relations strip `#` and no production MDB contains one. [V]
   * **D4 – Configuration properties whose values have no usable code are exported with zero values** (16 in Ratio). In every real MDB only graphic-scope properties are value-less. [V]
4. The incremental exporter **ignores the Class Creation per-property "export" checkbox** (`mdb_export_property_overrides`); only the full export honours it. [C, grep-verified]

---

## 1. Evidence base and method

All MDB work used the existing 32-bit ACE bridge (`MDBService.read_schema`, `read_tables`, `execute_batch`). Source MDBs were only copied; experiments ran on copies in the session scratchpad. SHA-256 of the Dalby and Lino sources was recorded before and verified unchanged afterwards. `git status` was clean throughout.

| MDB | Origin | Role |
|---|---|---|
| `…\WS\Seating\Seating\Dalby\pcr_data_com_ocd.mdb` (package 375) | SVN production workspace | known-good, 26 articles, 2 classes, 12 properties, 58 values |
| `…\WS\Seating\Seating\Lino\…` | production | known-good, 3 articles, 15 properties, 1,383 values |
| `…\1_WS_Templates\Seating_N1_Template\…` | template with example product | known-good, 4 articles, 17 properties, 5,137 values |
| scratch `seating`, `caper`, `ali` | earlier-session exports | extra evidence for scope codes `R`/`RV`, defaults |
| `…\WS\Tables\Tables\Ratio\…` (copy) | **live workspace, written by this tool** | evidence of what the tool actually produced |
| `Tables_Template` | template | empty Package table — cannot be used as an export target |

All populated MDBs share one schema: 50 `tCOMd_*` tables + `Plakfouten` + system tables, 52 declared FKs, 51 primary keys [V].

App-side evidence: `Desktop\ratio.mkproj` (13 base articles, 26 classes, 133 properties, 2,293 values) driven through the real exporter helpers (`_assignment_union`, `build_class_creation_scope`, `_value_code_map`, `_value_lengths`, `class_value_code`).

Not available [R]: any statement that an MDB is "valid for the target application" is limited to *structural validity as judged by Access constraints plus the invariants the production MDBs satisfy*. I could not run ProductStudio/pCon import, so semantic acceptance by the downstream tool is **unverified**.

---

## 2. Table relationship diagram

```
tCOMd_Package (PK PackageID)
 ├─FK→ tCOMd_Class (PackageID)  ◄─ unique (PackageID, ClassName)
 │      └─FK→ tCOMd_Property (ClassID)  ◄─ unique (ClassID, PropName)
 │             └─FK→ tCOMd_PropValue (PropertyID)  ◄─ unique (PropertyID, OpFrom, ValueFrom, OpTo, ValueTo, Raster)
 ├─FK→ tCOMd_Article (PackageID)  ◄─ unique (PackageID, ArticleCode)
 │      ├─FK→ tCOMd_ArticleClass (ArticleID)  ◄─ unique (ArticleID, ClassID)
 │      │       ╰┄ClassID┄(undeclared)→ tCOMd_Class
 │      ├┄CodeSchemeID┄(undeclared)→ tCOMd_CodeScheme
 │      └─FK→ tCOMd_ArtBase (ArticleID)   [name-keyed: ClassName, PropName, PropValue]
 ├─FK→ tCOMd_CodeScheme (PackageID)  ◄─ unique (PackageID, CodeSchemeName)
 │       ╰┄ Body tokens "CLASS:Property" ┄(by name, no FK)→ Class/Property
 ├─FK→ tCOMd_Text (PackageID)  ◄─ unique (PackageID, TextTypeCode, TextName)
 └─FK→ tCOMd_RelObj (PackageID)  ◄─ unique (PackageID, RelObjName)

Undeclared references (all verified orphan-free in Dalby, Lino, N1):
  Property.TextID, Property.HintTextID, PropValue.TextID, ArticleClass.TextID, Article.Short/LongTextID  → tCOMd_Text
  Property.RelObjID, PropValue.RelObjID, ArticleClass.RelObjID, Article.RelObjID                         → tCOMd_RelObj
  *.StatusInfoID → tCOMd_StatusInfo   (never populated in any MDB examined)
```

### 2.1 Declared vs undeclared [V]

Declared FKs relevant here (ADO `adSchemaForeignKeys`, all `CASCADE` update + delete): `Class.PackageID→Package`, `Article.PackageID→Package`, `CodeScheme.PackageID→Package`, `Text.PackageID→Package`, `RelObj.PackageID→Package`, `Property.ClassID→Class`, `PropValue.PropertyID→Property`, `ArticleClass.ArticleID→Article`, plus the PropertyGroup ones.

**Not declared**: `ArticleClass.ClassID→Class`, `Article.CodeSchemeID→CodeScheme`, all Text/RelObj/StatusInfo references. Experiment on a copy: inserting an `ArticleClass` with `ClassID=77777` and a `Property` with `TextID=987654` were **both accepted** by the engine. Cascade delete means deleting a Class silently deletes its Properties and Values.

### 2.2 Cardinality [V]

| Relation | Cardinality | Evidence |
|---|---|---|
| Package → Class / Article / CodeScheme | 1 : N | declared FK |
| Class → Property | 1 : N; a Property belongs to exactly one Class (`Property` has **no PackageID**; package scope is reached through Class) | schema |
| Property → PropValue | 1 : N; 0 values allowed only for graphic/relation-scope properties (§5.3) | 6 MDBs |
| Article ↔ Class | N : M via `ArticleClass`; real data: 2 classes per article (`*_ATTR`, `*_OPT`), `ArticleClassOrder` 100, 110 | Dalby 52 links / 26 articles |
| Article → CodeScheme | N : 1 in production (Dalby: 26 articles on 2 schemes; Lino 3 on 1); the app's older 1:1 naming assumption does not hold | Dalby/Lino |
| CodeScheme body ↔ ArticleClass | the set of classes named in a scheme's tokens **equals** the set of classes linked to each article that uses it | verified, 0 mismatches in Dalby, Lino, N1, ali |
| Value text sharing | N : 1 (Dalby 58 values → 43 TextIDs; N1 5,137 → 2,614) | dedupe by `(type,name)` |

### 2.3 Tables unrelated to the Class Creation export [V/C]

Price, GlobalPrice, PriceList2, DistributionRegion*, Manufacturer, TaxScheme*, Table/TableColumn/TableLine, Val2Mat*, Package2Mat/Article2Mat, Transfer*, UserFilter, Rounding*, Packaging, ODBColumn, OfmlType, Identification, SetPart, ClassificationSystem/ArticleClassification, DataControlTable, `Plakfouten`, `MSys*`, TextCategory/TextLanguage.

Owned by *other* workflows but referenced by Class Creation rows: `tCOMd_Text` (Text workflow), `tCOMd_RelObj`/`Relation`/`RelObjRel` (Relations workflow), `tCOMd_Article`/`Package`/`ComGroup` (Articles/Product).

`PropertyGroup`, `PropertyGroupProp`, `ArticlePropertyGroup` are empty in every MDB examined and are written by no workflow — **out of scope**. `tCOMd_ArtBase` is written by the full export only (§7, G3).

---

## 3. Source entity → MDB table mapping

Source model (`models/engineering_class.py`): `EngineeringClass{name, properties[]}` → `ClassPropertyAssignment{property_id, property_name, width, placement, type, usage, text_block, relation_object, values[]}` → `ClassValue{value_id, code, value, source}`. Product Range and Article Set affect **only which classes an article receives and which values it carries** — there is no Product Range or Article Set table in the MDB [V: no such table; C: `classes_for_article`, `build_class_creation_scope`].

| Source concept | Resolved how [C] | MDB representation |
|---|---|---|
| Base Article | `xocd.base_code_entries` → `(source article id, base code)`; several source variants collapse to one MDB article | `tCOMd_Article` row (Articles workflow) — Class Creation only **looks it up** by `(ArticleID, ArticleCode)`, never inserts |
| Product Range | `split_classes_by_group` + `class_group_basis=range` → class **name prefix** (`_group_token`) | prefix of `com_ClassName` only |
| Article Set | `class_group_basis=article_set` → prefix from the set's base code | prefix of `com_ClassName` only |
| Class | `EngineeringClass.name` | `tCOMd_Class` |
| Class membership | `classes_for_article(...)` | `tCOMd_ArticleClass` + tokens in `tCOMd_CodeScheme.com_CodeSchemeBody` |
| Property | `ClassPropertyAssignment` | `tCOMd_Property` |
| Property value | `ClassValue` (authoritative), else PDM values restricted by `build_class_creation_scope` | `tCOMd_PropValue` |
| Property/value description | `text_block`, `text_block_name(...)_<code>` | `tCOMd_Text` row + `TextID` (Text workflow) |
| Relation object | `assignment.relation_object` | `Property.RelObjID` / `PropValue.RelObjID` (Relations workflow) |

### 3.1 Table-by-table field mapping (writer = incremental exporter) [C], validated against [V] data

**tCOMd_Class** — writer: Class Creation

| Column | Value written | Notes |
|---|---|---|
| `com_ClassID` | `max(existing)+1` over the **whole table** | production IDs are sparse and large (Dalby 10123/10124) |
| `com_PackageID` | `session.package_id` | declared FK |
| `com_ClassName` | engineering class name | ≤ 50 chars [V engine]; unique per package, **case-insensitive** [V engine] |
| rest | session prototype (`StatusInfoID` NULL) | |

**tCOMd_ArticleClass** — writer: Class Creation

| Column | Value | Notes |
|---|---|---|
| `com_ArticleClassID` | `max+1` | |
| `com_ArticleID`, `com_ClassID` | looked-up IDs | unique pair [V engine] |
| `com_ArticleClassOrder` | 100, 110, 120… in class order per article | all MDBs use +10 steps from 100 |
| `com_TextID` | **NULL** | production rows carry `propclass` texts ("Features", "Finishes") — see G2 |
| `com_RelObjID` | NULL | |

**tCOMd_CodeScheme** (`com_CodeSchemeBody`) — writer: Class Creation. Existing body kept verbatim; missing `CLASS:Property` tokens appended as `TOKEN, ,TOKEN`. Shared scheme + unselected users → clone-on-write (`<root>_CS<8 hex>`, ≤ 30 chars). Body prefix is `@` repeated per base-code character. [C]

**tCOMd_Property** — writer: Properties & Values

| Column | Value | Real-data check |
|---|---|---|
| `com_PropertyID` | `max+1` | |
| `com_ClassID` | class looked up by exact name | |
| `com_PropName` | `_prop_ident(name)`: `[A-Za-z0-9_]`, starts with a letter, else `P_` prefix | ≤ 50 [V]; unique per class, case-insensitive [V] |
| `com_PropTypeCode` | `assignment.type[:1]`, default `C` | **all 6 real MDBs: 100 % `C`** |
| `com_PropScopeCode` | `RG` if usage starts with "g" else `C` | real MDBs also hold `R` (9), `RV` (1) — written by no workflow |
| `com_PropPosition` | `100 + placement*10` | real: steps of 10 from 100, gaps allowed (Dalby 100…130,180,190) |
| `com_TextID`, `com_RelObjID` | reused only on **unique** natural-key match, else NULL | Dalby: 3 properties legitimately have NULL text |
| `com_PropDigits` | `max PDM code length` else `len(name)` | **D2** |
| `com_PropDecDigits` | 0 | all real 0 |
| `com_PropInfoPicPrefix` | **always a string** (`''` if none) | NOT NULL — engine rejects NULL [V] |
| `PropPrintCode`, `PropObligatory`, `PropAddValues`, `PropRestrictable`, `MultiOption`, `PropEAPos` | session prototype/defaults | real: `'0'`, True, False, False, False, 0 in **every** row examined |

**tCOMd_PropValue** — writer: Properties & Values

| Column | Value | Real-data check |
|---|---|---|
| `com_ValueID` | `max+1` | |
| `com_PropertyID` | parent | declared FK |
| `com_PropValPosition` | `100 + n*10` in value order | uniqueness **not** enforced [V]; none duplicated in real data |
| `com_PropValOpCodeFrom` | `EQ` | 100 % of the real values checked (Dalby, Lino, N1: 6,578); `OpCodeTo`, `ValueTo`, `Raster` all `''` |
| `com_PropValueFrom` | exported code | NOT NULL, not `''`, ≤ 30 [V engine]; max real length 8 |
| `com_TextID` | reused on unique match of `(propvalue\|optionvalue, <TextBlock>_<code>)`, else NULL | real: value text names are `<Prop>_<code>` **or** bare `<code>` when shared |
| `com_RelObjID` | NULL (Relations workflow fills) | |
| `com_PropValIsDefault` | always `False` | real MDBs have defaults (seating 9, N1 3, Lino 2) — see G1 |

---

## 4. Required vs optional field matrix [V — engine-enforced unless noted]

| Table.column | Required? | Default | Enforced by | Note |
|---|---|---|---|---|
| Class.ClassID / PackageID / ClassName | **required** | — | NOT NULL, PK, FK | name ≤ 50, unique with PackageID |
| ArticleClass.ArticleClassID / ArticleID / ClassID / ArticleClassOrder | **required** | — | NOT NULL, PK, FK(Article) | **ClassID not FK-checked** |
| ArticleClass.TextID / RelObjID | optional (NULL) | — | none | |
| Property.PropertyID / ClassID / PropName / PropPosition | **required** | — | NOT NULL | |
| Property.PropPrintCode, PropTypeCode, PropDigits, PropDecDigits, PropObligatory, PropAddValues, PropScopeCode, PropRestrictable, MultiOption, PropEAPos | required, **has DB default** (`'0'`,`C`,1,0,T,F,`C`,F,F,0) | yes | NOT NULL + default | may be omitted |
| Property.PropInfoPicPrefix | **required, no NULL** | `""` | NOT NULL | writing NULL is rejected (this was a past production defect) |
| Property.TextID / RelObjID / HintTextID | optional | — | none (no FK) | dangling value accepted → app must check |
| PropValue.ValueID / PropertyID / PropValPosition / PropValueFrom | **required** | — | NOT NULL | `ValueFrom` also rejects `''` and > 30 chars |
| PropValue.OpCodeFrom, OpCodeTo, ValueTo, Raster, IsDefault, SuppressText | required, default | `EQ`,`''`,`''`,`''`,F,F | | omit to take default |
| PropValue.TextID / RelObjID / TransferFilterString / DateFrom / DateTo / PropInfoPic | optional | NULL | none | all NULL in every real MDB except Text/RelObj |
| *.StatusInfoID, sys_tmpID, sys_tmpTag | optional | NULL | none | `StatusInfoID` non-NULL count is **0** in all examined MDBs |

Engine experiments (copy of Dalby; every probe one transaction) [V]:

| Probe | Result |
|---|---|
| Property with only required columns | accepted |
| Property `(class, 'exp_a')` vs existing `Exp_A` | **rejected** — uniqueness is case-insensitive |
| Property unknown `ClassID` | rejected (FK) |
| Property `PropInfoPicPrefix = NULL` | rejected |
| Property unknown `TextID` | **accepted** (no FK) |
| Property / Class name 51 chars | rejected (50 limit) |
| PropValue unknown `PropertyID` | rejected (FK) |
| PropValue code `a` vs existing `A` | **rejected** — case-insensitive |
| PropValue code 31 chars / `''` / NULL | rejected |
| PropValue duplicate `PropValPosition` | **accepted** |
| PropValue unknown `TextID` | accepted |
| ArticleClass unknown `ClassID` | **accepted** |
| ArticleClass duplicate `(Article, Class)` | rejected |
| Class `dalby_attr` vs `DALBY_ATTR` | rejected |
| Class name `Dalby.Weird-Name` | **accepted** — no character restriction in the engine |

---

## 5. Export requirements

### 5.1 Minimum set for a valid Properties/Values export [V/C]

Tables written: `tCOMd_Class`, `tCOMd_ArticleClass`, `tCOMd_CodeScheme` (body only), `tCOMd_Property`, `tCOMd_PropValue`. Prerequisites that must already exist: `tCOMd_Package` row, `tCOMd_Article` rows for each selected base article. Text and RelObj rows are **not required** for validity (NULL is legal), but a property without a `TextID` renders without a label.

### 5.2 Identity, ordering, duplicates

* **IDs**: allocate `max(column over entire table)+1`, never package-scoped. Production IDs are sparse, so IDs must never be assumed contiguous or reused. [V]
* **Natural keys** used to match existing rows: Class `(PackageID, name)`, Property `(ClassID, name)`, Value `(PropertyID, code)`, all compared case-insensitively (matches the engine's unique indexes). [V]
* **Ordering**: positions are written in steps of 10 from 100; engine does not enforce uniqueness, but all real data is unique, so keep it unique. [V]
* **Duplicates**: dedupe values per property by case-insensitive code (the engine would reject the second one and fail the whole transaction). Dedupe must happen **after** code normalisation (D3), otherwise `ZMA` and `ZMA#` collapse late. [C/R]
* **Shared classes across selected articles**: union assignments by property id; merge values by `(value_id, code)`. [C]

### 5.3 Zero-value properties [V]

| MDB | zero-value properties by scope |
|---|---|
| Dalby | 4 × `RG` |
| Seating | 1 × `R` |
| Caper | 7 × `R` |
| Lino, N1, Ali | none |

**No `C` (configuration) property has zero values in any real MDB.** A zero-value `RG`/`R` property is therefore legitimate; a zero-value `C` property is a data defect (D4).

### 5.4 Deleted / excluded items

* **Nothing is ever deleted** by the incremental workflows; absent source items simply produce no row. Cascade deletes in the engine make any future delete implementation dangerous (deleting a Class removes Properties and Values). [V/C]
* `com_StatusInfoID` is populated in **no** examined MDB. `tCOMd_StatusInfo` holds labels (`New`, `Modified`, `OK`, `Deleted`, …) but nothing in the data uses them. **Assumption [R]:** they are used only by ProductStudio's own compare UI; do not write them.
* "Excluded": the Articles-page Export column excludes articles; the Class Creation per-property checkbox (`mdb_export_property_overrides`) excludes properties but is honoured **only by the full export** (`OcdExportService._mdb_export_classes`). The incremental Properties & Values workflow ignores it (finding 4).

---

## 6. Recommended export sequence and validation checks

### 6.1 Sequence (respects declared FKs and the undeclared dependencies)

```
0. Preconditions   Package exists · Articles exported for every selected base · session not legacy
1. tCOMd_Class     insert missing (by name) — needs Package
2. tCOMd_CodeScheme   extend/clone bodies — needs Classes (tokens name them) — tokens must be valid (D1)
   tCOMd_Article.CodeSchemeID reassign only when cloning
3. tCOMd_ArticleClass insert missing (article, class) — needs Article + Class
4. tCOMd_Property  insert missing (class, name) — needs Class (declared FK)
5. tCOMd_PropValue insert missing (property, code) — needs Property (declared FK)
6. (other workflows) Text → TextID links · Relations → RelObjID links
```

Steps 1–5 run in one transaction per workflow with read-back counts (current behaviour [C]). Note the ordering consequence **[V]**: between Class Creation and Properties & Values the MDB is *internally inconsistent by design*: the live Ratio MDB has 72 CodeScheme tokens pointing at 0 existing Property rows. Validity of a package is therefore only meaningful **after step 5**.

### 6.2 Pre-write checks (spec for implementation)

| # | Check | Source of rule |
|---|---|---|
| P1 | Class name ≤ 50 chars, case-insensitively unique within package; **matches `[A-Za-z0-9_]+`** | engine + D1 |
| P2 | Property ident ≤ 50, matches `[A-Za-z][A-Za-z0-9_]*`, unique per class case-insensitively | engine + `_prop_ident` |
| P3 | Value code non-empty, ≤ 30, contains no `#`, unique per property case-insensitively **after** normalisation | engine + D3 |
| P4 | `PropDigits ≥ max(len(code))` and `≥ assignment.width` | invariant in 6/6 MDBs (D2) |
| P5 | A `C`-scope property has ≥ 1 exported value, else block or warn | invariant in 6/6 MDBs (D4) |
| P6 | `PropInfoPicPrefix` is a string | engine NOT NULL |
| P7 | Every `TextID`/`RelObjID` written exists (no FK to rely on) | undeclared FKs |
| P8 | Every selected base article exists with matching `(ID, code)` | current check |
| P9 | Attached production workspace: class identity must be resolvable (existing stop-with-zero-writes rule) | existing behaviour |
| P10 | Duplicate-name classes in MDB: skip links and warn (existing) | existing behaviour |

### 6.3 Post-write checks

| # | Check |
|---|---|
| Q1 | Row counts ≥ previous + inserted (existing) |
| Q2 | No orphan against the 8 declared FKs **and** the undeclared ones: ArticleClass→Class, Article→CodeScheme, all TextID, RelObjID |
| Q3 | **Every `CLASS:Property` token of every CodeScheme body resolves to a Property row** (0 unresolved in Dalby, Lino, N1, ali) |
| Q4 | For every article, class set in its scheme body equals its `ArticleClass` set (0 mismatches in Dalby, Lino, N1, ali) |
| Q5 | `max(len(ValueFrom)) ≤ PropDigits` for every property |
| Q6 | No `C`-scope property without values |
| Q7 | Package-scoped unique-index sweep (Class, Property, Value natural keys) |
| Q8 | Source MDB hash unchanged for dry runs; copy-based harness for real validation (`scripts/validate_real_mdb_incremental.py`) |

Q3/Q4 are the checks that would have caught D1 and are **not implemented today**.

---

## 7. Findings from real data

### D1 — `.` in a class name breaks CodeScheme tokens [V + C]

Live Ratio MDB, article `RYSCRMDL.` (code ends in `.`):

```
Class     : RYSCRMDL._ATTRIBUTE, RYSCRMDL._OPTION
CodeScheme: @,@,@,@,@,@,@,@,@,_ATTRIBUTE:Width, ,_ATTRIBUTE:Material_Type, ,_OPTION:Finish, ,_OPTION:Bracket_Finish
```

The token should be `RYSCRMDL._ATTRIBUTE:Width`. Cause [C]: `ClassCreationMdbExportService._TOKEN = r"[A-Za-z0-9_]+:[A-Za-z0-9_]+"` is applied with `findall` to bodies produced from class names; `.` is not in the class, so the class prefix is silently cut. The engine accepts both the class name and the body. All 13 other classes in that MDB are unaffected. Production MDBs contain no such class name. The Ratio MDB is **not repaired** by this investigation (read-only copy only).
Decision needed: forbid `.` (sanitise base code → class token) **or** widen the token grammar.

### D2 — `PropDigits` too small [V]

`_value_lengths` measures PDM value codes; the exported code comes from `class_value_code(...)` (class code first). Example (Ratio `RY3XB_ATTRIBUTE` / "Access detail (A)"): class width 2, codes `N, A, FN, FA`, PDM codes empty → `PropDigits = 1`. Six properties affected in the Ratio selection (`Access_Detail_A` ×3 classes; `Fabric_Type` ×3 — the latter may be partly the `#` effect, not separated). In all six real MDBs `PropDigits ≥ max(len(ValueFrom))` holds for **every** property (e.g. `PLC` 10 vs 8, `Fabric_Colour` 6 vs 5).
Recommendation [R]: `Digits = max(assignment.width, max exported code length)`; check P4/Q5.

### D3 — `#` in value codes [V]

51 of 2,293 Ratio values (e.g. `Fabric_Type`: `ZMA#`). `PropertiesValuesMdbExportService` writes `class_value_code(...)` verbatim. The full export (`_value_code_map`), Text and Relations strip `#`. Zero values with `#` in all 6 real MDBs (0 of 6,774 values). A past Text-stage refusal on Lino (`1FD#`) was patched downstream rather than at the source. Recommendation [R]: normalise once, in the Properties & Values writer, before dedupe.

### D4 — Configuration properties with zero values [V]

16 Ratio properties (e.g. `RY3SCRNNB_ATTRIBUTE.Type`): their only value has no code in PDM and no class code, so it is skipped; the property is exported with no values. Real MDBs: never. Recommendation [R]: surface in preview as an error/warning (check P5) rather than writing a property pCon cannot populate.

### Fidelity gaps relative to hand-authored MDBs (validity not affected) [V/C]

| ID | Gap | Evidence |
|---|---|---|
| G1 | `PropValIsDefault` always `False` | real MDBs hold defaults (Seating 9, N1 3, Lino 2, Dalby 1) |
| G2 | `ArticleClass.TextID` NULL (`propclass` texts "Features"/"Finishes" exist in production) | Dalby, N1 |
| G3 | `tCOMd_ArtBase` (article → class/property/value pin, e.g. `PLC`) not written by the incremental path; written by full export | Dalby 26 rows, N1 4 |
| G4 | Scope codes `R`, `RV` never produced | seating, caper |
| G5 | Per-property export checkbox ignored by incremental export | finding 4 |

---

## 8. Example record flow (property + values, real data)

Dalby (production, package 375), property **`Top_Finish`**:

```
tCOMd_Package      375  'dalby'
  tCOMd_Class      10124 'DALBY_OPT'                       (PackageID 375)
    tCOMd_Property  PropName 'Top_Finish'  Scope 'C'  Type 'C'  Position 110
                    Digits 3  TextID→ 'Top finish'(type 'property')  RelObjID NULL  InfoPicPrefix ''
      tCOMd_PropValue Position 100  Op 'EQ'  From 'BRC'  TextID→ type 'propvalue' name 'BRC'  RelObjID→ 19569
      tCOMd_PropValue Position 110  Op 'EQ'  From 'BSE'  …                                  RelObjID→ 19569
      tCOMd_PropValue Position 120  Op 'EQ'  From 'OAK'  TextID shared with Frame_Finish.OAK  RelObjID NULL
      …30 values, codes all 3 chars = Digits
tCOMd_Article      20314 'NODLE100' ──ArticleClass (order 110)──► Class 10124   (CodeSchemeID 6335)
tCOMd_CodeScheme   6335 'NODLE100'  body '@,@,@,@,@,@,@,@, ,DALBY_ATTR:Access_Cutout,DALBY_ATTR:Cable_leg,DALBY_OPT:Frame_Finish, ,DALBY_OPT:Top_Finish'
```

Note the shared text: `OAK` is one `Text` row referenced from two properties' values (`TextName 'OAK'`), so value texts are keyed by name, not by property.

---

## 9. Unresolved questions and assumptions (owner decisions)

1. **D1**: forbid `.`/special characters in class tokens, or extend the token grammar? And repair `RYSCRMDL.` in the live Ratio MDB (not touched here).
2. **D2**: confirm `Digits = max(width, max code length)` is acceptable to pCon (assumed from the "accepts its values" comment in `_value_lengths`; not tested in pCon).
3. **D3**: is a trailing `#` ever meaningful downstream? Production data says no; semantic meaning in PDM Order Codes is unconfirmed.
4. **D4**: block, warn or allow zero-value `C` properties?
5. **G1**: where would `IsDefault` come from? No source field exists in `ClassValue`; the Fabric-default work (see project memory) is separate.
6. **G3**: should the incremental path own `tCOMd_ArtBase` (needed for `PLC` pins), or stay with the full export?
7. **G5**: should the per-property export checkbox apply to incremental exports?
8. **ID allocation**: production IDs are huge and sparse. Whether ProductStudio re-maps IDs on import or retains them is **unknown** — `max+1` is safe inside one MDB only.
9. **Downstream acceptance**: ProductStudio/pCon import of an MDB written by these workflows has not been exercised in this investigation.
10. **StatusInfo**: assumed unused outside ProductStudio's compare UI; no MDB sample contradicts this but none proves it.
11. The Ratio export is mid-flight (Class Creation done, Properties & Values pending). Its 72 unresolved tokens are expected, not a defect, until step 5 runs.

---

## 10. Reproduction

Throw-away scripts used (not committed; scratchpad `C:\Users\siaoca\AppData\Local\Temp\claude\s\873719985349\scratchpad\`): `dump_schema.py` (ADO schema), `trace.py` / `vals.py` / `cross.py` (record tracing and orphan sweeps), `tokens.py` (token and class-set checks), `experiments.py` (engine probes on `exp_dalby.mdb`), `ratio_pv.py` / `ratio_zoom.py` (exporter logic on `ratio.mkproj`). They use only `MDBService` reads plus `execute_batch` on copies.
