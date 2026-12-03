# Article Workflow – Complete MDB Export Requirements Investigation

Branch `main`. This document records the original investigation and subsequent implementation status; it is not a claim that the local application or MDB runtime was tested.

**Runtime tests and application launch were not performed during the original investigation. Later code/test additions are listed in the implementation status below; their runtime execution remains pending.**

Evidence legend: **[V]** verified in code or in a real MDB · **[A]** assumption · **[U]** unresolved question.

---

## 0. Scope, method and caveats

* Code read statically: `services/article_mdb_export_service.py`, `workflow_mdb_export_service.py`, `mdb_export_session_service.py`, `relation_mdb_export_service.py`, `text_mdb_export_service.py`, `class_creation_mdb_export_service.py` (CodeScheme part), `ocd_export_service.py` (legacy full build), `relation_link_policy.py`, `models/*`, `ui/pages/articles_page.py`, engineering member/reduction/initialization services.
* MDB evidence: read-only (`Mode=Read`, ACE OLEDB, 32-bit PowerShell). Small MDBs (Caper, Ali, Seating / Seating_N1 / Tables templates) were copied to the scratchpad and inspected there. A survey of every series `pcr_data_com_ocd.mdb` under `C:\HermanMillerOFMLSVN\Staging\HermanMiller` was read in place, excluding `Backup of…`, `Catalogue` and `HermanMiller_old`. **87 files, 1,161 `tCOMd_Article` rows**, called "the survey" below. Survey scripts are in the session scratchpad, not in the repo.
* **[U] The screenshots were not attached to the task text I received.** Field names come from the task list. "Cor" does not map to any column I can identify; see §9.
* Environment notes: `…\WS\Tables\Tables\Ratio\*.ldb` lock files are held by another live process (that workspace is open elsewhere, `pcr_workspace.lock` is dated today). I did not create or remove them. `ui/widgets/maintenance_source_tabs.py` appeared as modified in `git status` during the session; it was not in the initial status and I did not touch it.

---

## A. Complete Article field mapping

### A.1 Where each screenshot field really lives **[V]**

Every field in the task's two lists is a column of one table, `tCOMd_Article` (schema read from Caper MDB):

| pCon / task field | `tCOMd_Article` column | DB nullability |
|---|---|---|
| Article code | `com_ArticleCode` | NOT NULL |
| Type | `com_ArticleTypeCode` | NOT NULL |
| Order unit | `com_OrderUnitCode` | NOT NULL |
| Discountable | `com_Discountable` | NOT NULL |
| Short-text-block | `com_ShortTextID` → `tCOMd_Text` | nullable |
| Long-text-block | `com_LongTextID` → `tCOMd_Text` | nullable |
| Relation-object | `com_RelObjID` → `tCOMd_RelObj` | nullable |
| Code-scheme | `com_CodeSchemeID` → `tCOMd_CodeScheme` | nullable |
| Export-filter | `com_TransferFilterString` | nullable |
| OFML-type | `com_OfmlTypeID` → `tCOMd_OfmlType` | nullable |
| ODB-ma | `com_ODBMF` | nullable |
| ODB-prc | `com_ODBPK` | nullable |
| ODB-name | `com_ODBName` | nullable |
| ODB parameter | `com_ODBParam1`…`com_ODBParam9`, `com_ODBParams` | nullable |
| (not in the list) | `com_PackageID` | NOT NULL |
| (not in the list) | `com_ComGroupID` | NOT NULL |
| (not in the list) | `com_FastSupply`, `com_StatusInfoID`, `sys_tmpID`, `sys_tmpTag` | nullable |

So "Relation-object, Code-scheme, Export-filter, OFML-type, ODB-*" are **not separate relation or code-scheme records**. They are columns of the same article row, and the relation / code-scheme rows they point to are separate tables (§B).

### A.2 Field-by-field matrix

Source-MDB column is the PDM-side origin. The workbench reads PDM, not an MDB, so "source" is a PDM / engineering property.

| UI field | Application property | Source | Target (`tCOMd_Article` unless noted) | Requirement | Value source | Current behaviour (file:line) | Gap |
|---|---|---|---|---|---|---|---|
| Source Article / Base Article | `Article.code`; `MemberArticle.reduced_article` | PDM article code → `reduced_article` | `com_ArticleCode` | Mandatory (NOT NULL; natural key) | PDM + engineering reduction | `ArticleMdbExportService._base_articles` uses `resolve_base_identities` (reduced_article → `base_length_overrides` → price base); one row per base code (`article_mdb_export_service.py:85-135`). Matched by code case-insensitively, existing row updated, otherwise insert | None found; ambiguous (>1 destination rows) is skipped with a warning (`:329-335`) |
| – | `session.package_id` | session | `com_PackageID` | Mandatory (NOT NULL) | Generated / session | `row_values` (`:358`); session package checked to exist (`:252-262`) | None |
| – | package row `com_ComGroupID` | `tCOMd_Package` | `com_ComGroupID` | Mandatory (NOT NULL) | Package | Package's own `com_ComGroupID`, falling back to first `tCOMd_ComGroup` (`:253-262`, `:359`) | Fallback "first ComGroup" could pick a foreign group in a multi-group MDB. Survey: Ratio_Rebuild has 100 of 152 articles whose group differs from the package group, so equality is not guaranteed in real data **[V]** |
| Type | none | – | `com_ArticleTypeCode` | Mandatory | Application constant | Hard-coded `"C"` on insert and on update (`:357`) | No `P` (plain) path. **[V]** spec `xocd_4.3.2_en.md` ~L337: `P` = plain, `C` = configurable. All 1,161 surveyed rows are `C` |
| Order unit | none | – | `com_OrderUnitCode` | Mandatory | Application constant | Hard-coded `"C62"` (`:360`) | None for current data: all 1,161 rows are `C62`. Spec also allows `MTR`, `MTK` |
| Discountable | none | – | `com_Discountable` | Mandatory | Application constant | Hard-coded `True` (`:359`) | None for current data: all 1,161 rows are `True` |
| Short Text | `MemberArticle.short_description` (UI default: product-type name, `articles_page.py:1614`) | PDM / UI | `com_ShortTextID` → `tCOMd_Text` (`artshort`, name = base code) | Optional at DB level. Functionally expected: 1,140 of 1,161 rows have it **[V]** | Article creates/reuses placeholder; Text workflow fills content | Article export creates or reuses the package-local `artshort` row and links its ID in the same transaction. Text workflow finds the same natural key and fills language columns | Article owns placeholder identity/link; Text owns language content |
| Long Text | `MemberArticle.long_description` | PDM / UI | `com_LongTextID` → `tCOMd_Text` (`artlong`) | Same as short | Article creates/reuses placeholder; Text workflow fills content | Article export now creates or reuses the package-local `artlong` row and links its ID in the same transaction. Text workflow finds the same natural key and fills language columns | Real data: 96 of 1,161 long-text links point at an `artshort`-type text row, i.e. a shared or mis-typed row. Not reproducible by the app **[V]** |
| Relation Object | `MemberArticle.relation_object` (UI default `P_<base>`, `articles_page.py:1629`) | UI / engineering relations | `com_RelObjID` → `tCOMd_RelObj` | Optional in DB; 944 of 1,161 rows have it | Relation workflow | Article export looks up the relation object *by name* within the package and sets the id only if it exists, otherwise keeps the old value or NULL (`:378-392`). The Relation exporter later sets `com_RelObjID` from `RelationObject.article_codes` (`relation_mdb_export_service.py:394-397`) | Two independent resolvers (UI name here, `article_codes` binding there) **[U]** whether they always agree. `P_<code>` matches only 274 of 944 linked rows; `P_PRICING` 72; other `P_*` 598 **[V]** |
| Code Scheme | `MemberArticle.code_scheme` (UI default = base) | UI | `com_CodeSchemeID` → `tCOMd_CodeScheme` | Optional in DB (19 of 1,161 NULL); effectively required: Class Creation errors without it | Application | **UI value is ignored.** `scheme_name` is always the base code (`:118`, comment `:116-117`). Looks up the scheme named after the code, else (session mode only) inserts a minimum scheme `@,@,…` (`:336-351`) | The editable UI column has no effect on export. Real data: scheme name equals article code only 429 of 1,142 times (shared schemes are common, 91 shared groups) **[V]** |
| Export filter | none | – | `com_TransferFilterString` | Optional | Not written | Not mentioned anywhere in `services/` **[V]** (grep). Only inherited from the donor row on insert, see "Inherited columns" | See B.4 / D |
| OFML-type | none | – | `com_OfmlTypeID` → `tCOMd_OfmlType` | Optional in DB; 1,149 of 1,161 rows set | Package default | Not written; inherited from donor row on insert | See D-1 |
| ODB-ma / ODB-prc / ODB-name | none | – | `com_ODBMF`, `com_ODBPK`, `com_ODBName` | Optional in DB; set on 1,149 of 1,161 rows | Manufacturer, package and article-specific | Not written; inherited from donor row on insert | See D-1 and B.3 |
| ODB parameter | none | – | `com_ODBParam1..9`, `com_ODBParams` | Optional | – | Not written | **[V]** never populated in any of 1,161 rows. Safe to leave NULL |
| – | none | – | `com_FastSupply` | Optional | – | Not written; inherited | **[V]** `0` in all 1,161 surveyed rows (not NULL) |
| – | none | – | `com_StatusInfoID` | Optional | – | Not written; inherited | NULL in 1,128; `2` in 28; `3` in 5 **[V]** |

**Inherited columns (mechanism) [V].** On insert the row is `{PK, **proto, **values}` (`article_mdb_export_service.py:429`). `proto` is `session.prototypes["tCOMd_Article"]` for a session (`:245`), otherwise `SELECT TOP 1 *` (`:236`, `:248`). The prototype is captured:

* in `MdbExportSessionService.initialize`, from the template's first article row *before* the example rows are deleted (`mdb_export_session_service.py:304-310`, `:335-343`, delete at `:366`);
* in `MdbExportSessionService.attach_existing`, from `SELECT TOP 1 * FROM [tCOMd_Article]` **without a package filter** (`:115-119`, `:151-159`).

Columns a prototype carries and the exporter does not override: `com_OfmlTypeID`, `com_ODBMF`, `com_ODBPK`, `com_ODBName`, `com_ODBParam*`, `com_TransferFilterString`, `com_FastSupply`, `com_StatusInfoID`. Update of an existing row writes only `row_values`, so it never touches these (`:414-417`).

---

## B. Additional mandatory MDB records and relationships

### B.1 Referential graph around an article **[V]**

```
tCOMd_Manufacturer ← tCOMd_ComGroup ← tCOMd_Package ← tCOMd_Article
                                          │               ├─ com_OfmlTypeID    → tCOMd_OfmlType  (package-owned)
                                          │               ├─ com_CodeSchemeID  → tCOMd_CodeScheme (package-owned)
                                          │               ├─ com_RelObjID      → tCOMd_RelObj → tCOMd_RelObjRel → tCOMd_Relation
                                          │               ├─ com_Short/LongTextID → tCOMd_Text (package-owned)
                                          │               ├─ com_ODBMF/PK/Name ≈→ tGEOd_Package / tGEOd_Object (in pcr_data_geo_odb.mdb, no FK)
                                          │               └─ com_TransferFilterString ≈ tCOMd_TransferFilter / TransferCondition via tCOMd_DistributionRegion.com_ArticleTFilterID (no FK)
                                          └─ tCOMd_DistributionRegion, tCOMd_PriceList2 …
```

Survey: **0** article rows reference a code scheme, relation object or text row from a different package **[V]**. Every link is package-local.

### B.2 `tCOMd_OfmlType` (package-owned)

Every package has two common rows, labelled `ANY` (`ofml/xoi/xOiAnyArticle`) and `ODB` (`ofml/oi/OiOdbPlElement`). The ids differ per package: Caper uses 1 and 2, Ali and Seating_N1 use 855 and 856. Survey of the types used by articles **[V]**:

| OfmlType row | Articles |
|---|---|
| `ODB` (`oi/OiOdbPlElement`) | 1,059 |
| `ANY` (`xoi/xOiAnyArticle`) | 84 |
| NULL | 12 (Ratio and Ratio_Rebuild only; ODB columns also empty) |
| `PG_ODB` (`layout_studio/lsOdbPlElement`) | 4 |
| `PG` (`layout_studio/lsPlanning`, `symbol/SbPlanning`) | 2 |

`ANY` articles still carry ODB name, MF and PK (84 of 84), so `ANY` is not "no ODB" **[V]**. The Product workflow copies package-default OfmlType rows from a donor package with new ids (`product_mdb_export_service.py:1351-1371`). So the article's OfmlTypeID must be resolved **after** that, against the target package's own rows. See D-1.

### B.3 ODB mapping (answers §5) **[V]**

* All three of `com_ODBMF`, `com_ODBPK`, `com_ODBName` are on **every** article row. They are not "only on one row"; the single-row look in the screenshots matches what the app does today (§D-1): only the donor row carries them.
* **MF** is `hmx` in 1,149 of 1,149 non-empty rows (the manufacturer code in `tGEOd_Manufacturer`).
* **PK** is the ODB package program code. It equals the OCD package's `reg_ProgramCode` in 929 of 1,161 rows. The 232 exceptions are a deliberate cross-package reference to a *sibling ODB package*: `ratio_rebuild` vs program `ratio_rebuild_full` (100), `oe1_tables`, `oe1_boundary`, `morse_tables_*`, `civic_tables_*` and so on. So PK cannot be assumed equal to the program code.
* **Name** is an ODB root object name in `pcr_data_geo_odb.mdb` (`tGEOd_Object.geo_ObjectName`, `geo_ObjectRoot = True`). The pattern is `W_<article code>` in only 674 of 1,161 rows (+6 with a suffix such as `W_MRF1_NEW`). 466 are `W_<other>`: shared geometry (`W_AERON` across many Aeron articles), model names (`W_SCREEN`) and so on. So it is **not derivable from the article code**. 1,057 of 1,147 names resolve to an object in the series' own ODB MDB; the rest (Power_Units 8, Ratio_Rebuild 74, Revive 8) point elsewhere.
* **ODB parameters** (`com_ODBParam1-9`, `com_ODBParams`): empty in all 1,161 rows. Not required in practice.
* **Varies by OfmlType:** `PG` / `PG_ODB` (Layout Studio, Symbol) rows carry MF but a NULL ODB name (Symbol-PLG, LS-PG); the 12 NULL-OfmlType rows carry nothing.
* **Missing values:** no application code, spec text or DB constraint in this repo defines what pCon does. DB-level they are nullable. **[U]** Behaviour in pCon / Product Studio when ODB name is absent for an `ODB`-type article.
* **Nothing in the app writes the ODB MDB** (no `tGEOd_` writes anywhere in `services/`; `version_update_service` only updates the package version) **[V]**. So any `com_ODBName` the app writes points at geometry the user must supply separately.

### B.4 Export filter **[V]**

`com_TransferFilterString` is an article tag evaluated against the region filters: `tCOMd_DistributionRegion.com_ArticleTFilterID` → `tCOMd_TransferFilter` → `tCOMd_TransferCondition` (example, Mirra_Refresh: region `ANY` excludes tags matching `*-ALL*`, `*-ANY*`, `~EURO`, `~GBP`). Populated in 259 of 1,161 rows (22%). Values: `-ANY-EURO-GBP-NOPRICE` (177), `-ALL` (28), `BOTH` (17), `SINGLE` (15), `B2B` (14), `-EURO-GBP-NOPRICE` (5), `-GBP` (2), and one multi-line value. The rest are NULL, so "not filtered" is the common case. The tag vocabulary is manufacturer / series specific. **[U]** How `com_IncludeNull = False` (all four filters in Mirra_Refresh) interacts with the 78% NULL rows.

### B.5 Supporting records the Article export creates or needs

| Record | Created by Article export? | Notes |
|---|---|---|
| `tCOMd_CodeScheme` row | Yes (session mode only, `:336-351`) | Minimum body `@,@,…`. Class Creation later extends the body and requires a scheme named exactly the base code (`class_creation_mdb_export_service.py:122-127`) |
| `tCOMd_RelObj` / `tCOMd_Relation` / `tCOMd_RelObjRel` | No (Relations workflow) | Article only links by name |
| `tCOMd_Text` | Yes: Article creates blank `artshort` / `artlong` placeholders; Text fills them | Natural key is (type code, base article code); existing rows are reused, duplicates are not created, and existing translations are preserved |
| `tCOMd_OfmlType` | No | Created by the Product workflow when a new package is made |
| `tCOMd_TransferFilter` / `TransferCondition` | No | Manufacturer-level, expected to pre-exist |
| `tGEOd_*` | No | Out of scope |

---

## C. Default-resolution requirements

Classification of every Article field value:

| # | Class | Fields | Where resolved today |
|---|---|---|---|
| 1 | Application defaults | `ArticleTypeCode='C'`, `Discountable=True`, `OrderUnitCode='C62'` | Constants, `article_mdb_export_service.py:357-360`; legacy `ocd_export_service.py:1248-1253` |
| 2 | Manufacturer defaults | ODB-MF (`hmx`), Export-filter vocabulary, TransferFilter tables, `StatusInfo` | **Not resolved.** Implicit via donor row only |
| 3 | Category / template defaults | OfmlTypeID (package's `ODB` row), `FastSupply=0`, CodeScheme boilerplate columns (`CSVisibilityCode`, `CSInVisibleChar='-'`, `CSUnselectChar='X'`, `CSTrim`) | Only via `session.prototypes` (donor row). CodeScheme boilerplate **is** applied via `scheme_proto` |
| 4 | Article-specific values | Code, short / long text, relation object, code scheme, ODB name, ODB PK, export-filter tag, ODB MF-override for cross-package | Code, short/long, relobj, scheme: resolved. ODB name, ODB PK, tag: not resolved |
| 5 | Generated ids / relations | `com_ArticleID`, `com_CodeSchemeID`, session `article_map` / `scheme_map` | Max-id + 1 including ids recorded in the session (`:287-293`); reuse of a recorded id if free (`:420-425`); persisted by `export_to_session` (`:178-189`) |

Resolution order the app uses for a link column (relobj, scheme, text): existing valid link in an *attached* production workspace is preserved and reported (`relation_link_policy.decide`); otherwise incoming value wins.

---

## D. Current implementation gaps

Priority: **P1** = produces wrong or incomplete data, **P2** = incomplete or misleading, **P3** = polish.

| # | Gap | Evidence | Impact |
|---|---|---|---|
| **D-1 (P1)** | **OFML type, ODB MF / PK / Name are never computed, only copied from an arbitrary donor row.** On insert they come from `session.prototypes["tCOMd_Article"]` | `article_mdb_export_service.py:355-361` has no such keys. Prototype is `SELECT TOP 1 *`, unfiltered by package (`mdb_export_session_service.py:115-119`) or the template's first article (`:304-310`) | **(a)** Attached multi-package MDB: new articles inherit another package's ODB PK / name (e.g. `W_WC1`, PK `caper`) and another package's `OfmlTypeID` (FK pointing to another package, since OfmlType ids are package-specific). **(b)** Template with no example article (`Tables_Template` has 0 article rows **[V]**): `prototypes` has no article entry, so inserted rows have NULL OfmlType, ODB MF, PK and Name. **(c)** Seating template: first row is `MRF1 / mirra / W_MRF1_NEW`, copied into every new article of the new product **[V]** (inferred from code, not executed) |
| **D-2 (P1)** | Real-world check: a donor-inherited ODB name is the *same* string on all new rows. 466 of 1,161 production rows share or reuse names, so duplicates would not look wrong to a validator, but they bind the wrong geometry | Survey; B.3 | Silent wrong geometry reference |
| **D-3 (P1)** | OfmlType resolution is not tied to the Product workflow's package-default OfmlType rows (new ids) | `product_mdb_export_service.py:1351-1371` vs article prototype | FK could point to the donor package's row |
| **D-4 (P2)** | UI **Code Scheme** column is stored (`MemberArticle.code_scheme`) but ignored by export; scheme name is forced to the base code | `articles_page.py:1634`, `engineering_member_service.py:243` vs `article_mdb_export_service.py:116-118` | Editable field with no effect. Also the data source Class Creation depends on |
| **D-5 (P2)** | Minimum code-scheme body `@,@,…` is the app's own grammar. Real MDBs also use `CODE:CodeXXX` (179 rows), other `Class:Prop` forms (360) and empty (20). Only 589 + 13 match the app's grammar | Survey | Fine for Development flows; for attached production schemes the policy preserves them, which is right. No conflict, but the app cannot create the other grammars |
| **D-6 (P2)** | Relation object name resolved independently in two exporters (UI name vs `RelationObject.article_codes`) | `article_mdb_export_service.py:130-134` vs `relation_mdb_export_service.py:394-397` | **[U]** possible disagreement |
| **D-7 (P2)** | Attached Article type, discountability, order unit and ComGroup are overwritten | `services/article_mdb_export_service.py` | **Implemented:** attached rows preserve existing non-NULL values for these fields; template-initialized workspaces retain application defaults. Package ID remains scoped to the session package. Regression tests added; not run locally |
| **D-8 (P2)** | ComGroup fallback to "first `tCOMd_ComGroup` row" | `services/article_mdb_export_service.py` | **Implemented:** existing Article ComGroup is preserved; new Articles use the package ComGroup; missing package ComGroup fails safely rather than guessing. Regression tests added; not run locally |
| **D-9 (P2)** | No `P` (plain / non-configurable) article path | constant `"C"` | All 1,161 rows are `C` today, so no known need. Accessories-type products may need it **[U]** |
| **D-10 (P3)** | Read-back omitted application-owned Article attributes | `services/article_mdb_export_service.py` | **Implemented:** read-back now verifies ArticleTypeCode, Discountable and OrderUnitCode as well as existing IDs/links. Deferred OFML/ODB fields remain intentionally outside verification because the app does not resolve or write them. Regression tests added; not run locally |
| **D-11 (P3)** | Non-session `export()` uses a `TOP 1` Article prototype and does not create a missing Code Scheme | `services/article_mdb_export_service.py` | **Partially mitigated:** shared prototype hygiene strips unsafe OFML/ODB/export-filter identity fields for both session and non-session inserts. Legacy no-session scheme creation remains unsupported; no new behaviour added without a defined ownership/workflow rule |
| **D-12 (P3)** | Test fixtures do not include all OFML / ODB / TransferFilter columns | `tests/test_article_mdb_export_service.py` | **Partially addressed:** donor prototype fixture includes identity-bearing fields and tests ensure they are not inherited and existing values survive updates. Runtime tests not run locally |

---

## E. Conditional export requirements

| Dimension | Finding | Evidence / location |
|---|---|---|
| Configurable vs non-configurable | Spec: `C` configurable / `P` plain. App writes only `C` | **[V]** spec; `:357` |
| Manufacturer | Survey is Herman Miller only (ODB MF = `hmx`). Per-manufacturer variation is **not testable** from this repo's data | **[A]** others may differ. Manufacturer comes from `session.manufacturer_id` (`mdb_manufacturer.resolve_package_manufacturer`, two schema layouts A/B) |
| Article category (seating vs tables) | Seating templates have example articles. `Tables_Template` has none. Tables series use sibling ODB packages (`oe1_*`, `morse_tables_*`, `civic_tables_*`), so ODB PK ≠ program code | **[V]** survey and `Tables_Template` count |
| OfmlType | `ODB` is the norm (91%), `ANY` 7%, Layout Studio / Symbol rows carry a `PG*` type with a NULL ODB name | **[V]** B.2 / B.3 |
| Code scheme | Name == code: 429 of 1,142 linked rows. Shared schemes common. Body grammar varies | **[V]** |
| Relation object | `P_<code>` 274, `P_PRICING` 72, other `P_*` 598, none 217 | **[V]** |
| Attached vs template-initialized workspace | Preserve-existing-link policy applies only to scheme / relobj and only when `session.attached_existing` | `relation_link_policy.py`, `article_mdb_export_service.py:303` |
| Export filter | Present for 22%. Tag vocabulary depends on the manufacturer's TransferFilter definitions | **[V]** B.4 |

---

## F. Recommended implementation architecture

Not implemented. For review only.

1. **One `ArticleDefaultsResolver`** (new, inside `services/`), built once per export from the target MDB and session. It returns a typed record: `ofml_type_id`, `odb_mf`, `odb_pk`, `odb_name_rule`, `fast_supply`, `status_info_id`, `transfer_tag`, each with a **source label** (`package-default` / `manufacturer-default` / `donor` / `user` / `unresolved`) for the UI and the report. It never uses `SELECT TOP 1` across packages.
2. **Resolution rules (proposed, to be agreed):**
   * `com_OfmlTypeID` ← the target package's own `tCOMd_OfmlType` row labelled `ODB` (fall back to a user choice if absent). Resolved after the Product workflow has created the package defaults.
   * `com_ODBMF` ← manufacturer ODB code (see U-3). `com_ODBPK` ← the package's ODB program code (same as the program code by default; user override for sibling packages such as `oe1_tables`).
   * `com_ODBName` ← `W_<base code>` as a *proposal only*, marked *unverified* until it is checked against `tGEOd_Object` of the series' ODB MDB when that file is present. Never silently inherited from a donor.
   * Leave `com_ODBParam*`, `com_ODBParams`, `com_FastSupply=0`, `com_StatusInfoID` and the export tag at their verified defaults (NULL / 0 / NULL / NULL) unless the user provides a tag.
3. **Prototype hygiene:** at session creation and attach, capture the prototype *scoped to the session package*, and strip the identity-bearing columns (`com_OfmlTypeID`, `com_ODB*`, `com_TransferFilterString`) so they can only come from the resolver. If no scope-matching row exists, use the resolver defaults rather than an empty prototype.
4. **Make the UI Code Scheme column authoritative** (or hide it). The scheme name becomes `member.code_scheme or base`, and Class Creation looks the scheme up through the session `scheme_map` instead of `name == base_code`.
5. **Attached-workspace policy extended** to type / unit / discountable / ComGroup, using the existing `decide()`.
6. **Preview and validation:** dry-run shows the resolved defaults per article with their source, flags unverified ODB names, and extends read-back to every column the resolver owns.
7. **Keep ownership boundaries:** Text still owns text rows and back-fills ids; Relations still owns `tCOMd_Relation*`; Article remains the only owner of `tCOMd_Article` plus the minimum scheme.

---

## G. Prioritized implementation plan (controlled stages)

| Stage | Content | Depends on |
|---|---|---|
| 0 | Agree the unresolved questions in §9 (especially U-1 to U-4) | review |
| 1 | `ArticleDefaultsResolver` and package-scoped prototype capture (D-1, D-2, D-3). Unit tests against a fixture that **includes** the ODB / OfmlType columns (D-12) | Stage 0 |
| 2 | Write OfmlType / ODB MF / PK / Name on insert; on update only fill NULLs, never overwrite attached values | Stage 1 |
| 3 | Extend read-back verification and the dry-run report (D-10) | Stage 2 |
| 4 | Code Scheme column made authoritative, scheme lookup via session map (D-4, D-6) | Stage 1 |
| 5 | Attached-workspace preservation for the remaining columns and ComGroup rule (D-7, D-8) | Stage 2 |
| 6 | `P` (plain) article type and export-filter tag input, if confirmed necessary (D-9, B.4) | owner decision |
| 7 | Optional: ODB-name check against the series' ODB MDB, as a read-only validation | Stage 2 |

---

## 9. Unresolved questions (owner input needed)

* **U-1.** What is "Cor" in the screenshot field list? I found no matching column. Candidates: `com_ComGroupID` (product line) or a truncated "Code"/"Cost" label. Need the screenshot.
* **U-2.** Should `com_ODBName` be proposed as `W_<code>` (matches 58% of production rows) or always entered by the user? What is the rule for shared names such as `W_AERON`?
* **U-3.** Where should ODB MF come from for a new manufacturer? Today the only observed value is `hmx`. The session `manufacturer_id` is the OCD manufacturer code (`reg_ManufacturerCode`), and I did not verify it equals `tGEOd_Manufacturer.reg_ManufacturerCode`.
* **U-4.** What does pCon do with an `ODB`-type article whose ODB name or PK is empty or unresolved? No spec text found; not tested.
* **U-5.** Should plain `P` articles be exportable (accessories)?
* **U-6.** Export-filter tag: is a UI input needed, and which vocabulary applies per manufacturer? Also how `com_IncludeNull = False` treats NULL tags.
* **U-7.** The 12 NULL-OfmlType rows and 4 `PG_ODB` / 2 `PG` rows are special products (Ratio, Layout Studio, Symbol). Is any of them in scope?
* **U-8.** `docs/02_Domain/Repository/Tables/tCOMd_OfmlType.md` and `docs/02_Domain/PDM/PDM_MDB_Bridge/*` refer to `helpers/mdb_helper.py::resolve_ofml_type_id(preferred_code="ODB")`. That file is not in the repo or in the two baseline commits I checked. Treat those docs as describing a retired implementation. The `ODB` default they describe agrees with the survey.

---

## Appendix: verified facts at a glance

* Article insert writes code, `C`, package, ComGroup, `True`, `C62`, scheme id, relation id, and the short/long placeholder IDs. New Article rows do not inherit `com_OfmlTypeID`, ODB identity fields, or `com_TransferFilterString` from a generic prototype.
* ODB / OFML resolution remains deferred by the owner decision. The Article exporter strips `com_OfmlTypeID`, `com_ODBMF`, `com_ODBPK`, `com_ODBName`, `com_ODBParam*`, and `com_TransferFilterString` from its new-row prototype so it cannot copy a different article/package's identity. Existing Article rows retain their ODB fields on update.
* DB-mandatory (NOT NULL) columns on `tCOMd_Article`: `com_ArticleID`, `com_PackageID`, `com_ComGroupID`, `com_ArticleTypeCode`, `com_Discountable`, `com_ArticleCode`, `com_OrderUnitCode`. All are written by the app, so inserts will not fail on NOT NULL. The problem is functional completeness, not schema validity.
* Survey (87 MDBs, 1,161 articles): type `C` 100%, discountable `True` 100%, unit `C62` 100%, FastSupply `0` 100%, ODB params empty 100%, no cross-package links.

**Runtime tests and application launch have not been performed for the implementation commits recorded below.**


## Owner decisions and implementation notes

* Article type remains `C` for this phase; Code Scheme remains named after the base article code. The UI Code Scheme value is therefore intentionally not authoritative in this phase; changing its editability is a separate UI decision.
* ODB-MF, ODB-PK, ODB-name, ODB parameters, OFML type and export-filter mapping remain deferred. No values are inferred or fabricated. Existing ODB values are not modified; unsafe identity-bearing values are excluded from new-row prototype inheritance.
* Article export creates or reuses blank `artshort` and `artlong` records keyed by the base article code, then links their IDs to the Article row in the same MDB transaction. New placeholders start with blank language columns.
* Text export remains the owner of text content. It resolves the same (type, name) natural key, fills blank translations, preserves existing populated translations under its existing attached-workspace policy, and does not create duplicate rows for the placeholders.
* Reusable cross-workflow principle: a dependent workflow may create a stable placeholder when it needs a reference; it stores that ID immediately. The owning workflow later resolves the same natural key and populates the record. Reuse the existing record and preserve populated data unless the applicable replacement authorization is supplied. Apply this only to real dependency patterns; do not introduce broad abstractions or blur workflow ownership.
* Tests and application launch were not run as part of this implementation.


## Current implementation status (2026-12-03)

The following changes are committed on `main`:

| Area | Status | Commit |
|---|---|---|
| D-1: unsafe donor ODB / OFML / export-filter identity inheritance | Implemented: unsafe columns excluded from new-Article prototypes; existing values preserved on updates | Regression coverage committed; runtime not run |
| D-7: attached Article attributes | Implemented: existing type, discountability, order unit and ComGroup preserved | `79c88dc`, `53a47b8` |
| D-8: ComGroup selection | Implemented: no arbitrary first-group fallback; fail safely if a new Article has no package group | `7ea9316`, `ac6fac1` |
| D-10: Article read-back | Implemented: verify app-owned Article attributes as well as existing links/IDs | `d268234`, `eec40a9` |

D-4 is governed by the owner decision that Code Scheme remains named after the base Article code; the UI editability mismatch remains a separate UI cleanup. D-5 and D-9 remain deferred by scope (no grammar expansion or plain Article type support). D-6: mismatch diagnostics are implemented. Article export now warns when `MemberArticle.relation_object` disagrees with an explicit `RelationObject.article_codes` binding, continues to use the existing member-level Article-export value, and does not silently replace links. No precedence rule is inferred. D-11's unsafe prototype inheritance is mitigated by D-1, but legacy non-session Code Scheme creation remains unsupported and requires a separate schema-safe implementation.

No local Windows/ACE MDB tests have been executed for these commits. All added regression tests require execution in the local project environment before release.

## CI check after implementation commits (2026-12-03)

The GitHub Actions push run for `3d750fb` completed with these results:

- **Build Windows EXE:** succeeded.
- **Python Tests:** failed overall — 5,109 passed, 50 failed, 87 skipped, 8 deselected, and 22 subtests passed.
- The failure list did not include `tests/test_article_mdb_export_service.py`; the new Article read-back regression tests were therefore not identified as failures in this run.
- The 50 failures span other areas, including background export orchestration, UI/widget tests, pricing workflow tests, product export tests, and Windows-specific MDB bridge tests run on Ubuntu. They remain open and must be triaged separately; this run does not establish that all are environment-only.
- The run did not execute the Windows/ACE real-MDB integration validation. A successful EXE build is not a substitute for launching the application or validating an actual MDB export.

Run: [GitHub Actions run 47083738360](https://github.com/shivakumarji89/PDM-to-PCon-integration/actions/runs/47083738360).


## D-6 implementation note (2026-12-03)

Committed on `main`:
- Service: `80ab0e4` — Article export compares member-level relation names with explicit Relation Object Article bindings and reports disagreements as warnings.
- Test: `f2e7a61` — verifies that a mismatch is reported and the Article export's existing member-level relation binding is not silently replaced.

This is a safe diagnostic resolution, not a semantic precedence decision. Article export retains its current member-level source; Relation export continues to use explicit Relation Object bindings. The user has not approved changing either source's authority.
