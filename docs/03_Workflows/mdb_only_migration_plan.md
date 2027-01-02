# The MDB-only ProductStudio workspace

The MDB working copy is the only operational workspace of ProductStudio. The PDM
tab has been removed; PDM is a read-only source for fetching and enriching data.

Rule for every step: existing MDB data and identifiers are preserved, and a step
is done only when verified on a copy of a real MDB.

## Status

| Function | Working-copy implementation | Where in the MDB view |
|---|---|---|
| Product and ODB package identity | `working_copy_identity`; Full export creates the product from a template | Product page |
| OFML type and ODB fields, ODB root objects | `working_copy_odb`; written by Full and Incremental | Articles |
| VARCOND generation | `working_copy_varcond` merges the PDM-backed result; nothing removed | Relation Object, Pricing Relation |
| Relation and Text rebuild | `working_copy_rebuild`, additive only | Relation Object, Text |
| Reload Options | `working_copy_options`, matched by value codes | Class Creation |
| Reduction of newly linked articles | `ApplicationContext._reduce_linked_articles` | automatic on link |
| Code-scheme editing | `code_scheme_service`; only edited bodies are written | Articles, Class Creation |
| Pricing | `working_copy_pricing`: merge, end previous list, default list, product version, global price text | Pricing |

XOCD carries the scheme edits and the product version. It has no ODB article
fields and no default-list flag.

## Former PDM-only tools

| Tool | In the MDB view | Checked on a real MDB copy |
|---|---|---|
| Import & Compare | Class Creation. Scope comes from the MDB's article-to-class links; values are not narrowed per article | Luva: compare, Merge, Full, Incremental, XOCD (Overwrite not run) |
| Grouping Preview | Class Creation, read-only. Shows the grouping the builder would write, not the stored MDB rows | Luva |
| Scan & Compare with Text Master | Text, read-only on the snapshot; writes Data Centre staging | Luva (scratch staging database) |
| Value Table | Relation Object, read-only; shows the MDB's stored tables | Always, Luva |

Class values added in Class Creation or by Import & Compare are exported as
property values (`export_foundation._keep_class_values`).

## Validation 2027-01-01 (copies of real MDBs, MainWindow offscreen)

- VARCOND on Luva SuperProducts. PDM property names that differ from the MDB
  need a Substitution or Exclusion; otherwise the relation is not applied.
- Product creation from the Tables template, save/reopen, duplicate package.
- Full, Incremental and XOCD from one working copy. XOCD cannot hold relations
  linked to no relation object (logged) or an empty price list (not logged).
- The intermittent "not a valid path" read failure was not reproduced; reads and
  transactions are retried.

## PDM relation objects (not runtime verified)

`services/pdm_relation_transfer.py` runs whenever PDM data is linked, before the
PDM snapshot is replaced, and when a project is opened.

- Additive: MDB relation objects are never changed; one removed from the working
  copy after transfer is not brought back.
- Object and entry names are preserved. PDM-side `rel_obj_id` / `relation_id`
  are dropped; the exporters number the rows.
- Held for review ("PDM Match Report"): name already used, value / article already
  bound, unknown property in the body, or nothing it binds is in the MDB.
- Every PDM relation seen is saved with the working copy and retried on the next
  link.

## Fetch PDM Data in the MDB view (not runtime verified)

`ui/widgets/mdb_pdm_fetch.py`, offered on every workflow page and the Product
page. It fetches either every product behind the MDB's articles
(`MdbPdmEnrichmentService`) or selected products (`PDMService.load_product` for
one, the family load for several; whole families and ranges can be added), then
links them into the working copy. By default a populated MDB receives only
what relates to its own articles. "Review PDM -> MDB" is in MDB Actions.

A PDM property / option is treated as an MDB property only when it sits on a
class of a related article and its value codes confirm it
(`services/pdm_mdb_definition_matching.py`). A name alone never matches; unclear
cases stay separate and are listed in "PDM Match Report".
VARCOND Substitution/Exclusion choices are saved with the working copy.

## Added with the removal of the PDM tab (never run)

- Held PDM relations: Relation Object > MDB Actions > Held PDM Relations.
  Inspect, map body properties, edit bindings, accept, reject, restore. Edits and
  decisions are saved with the working copy.
- A later fetch adds newly offered values to linked and matched MDB properties and
  their classes (`services/pdm_value_enrichment.py`). A value with an existing
  code, a removed value and a code wider than the class property are not added.
- Fetch PDM Data: catalogue browsing, family / range adds, range exclusion, and
  adding to the loaded PDM data. The Product explorer is hidden in ProductStudio.
- Every ProductStudio export writes the MDB working copy. A template is created by
  Export Full MDB (Working Copy) after its Product identity is set.

## Known limitations

1. Nothing above has been verified at runtime. Existing tests that drive the PDM
   tab, its export branches or the removed handlers need rewriting.
   Edits made only in the PDM tab of an older saved project are not carried into
   the working copy; only its relation objects and linked PDM records are.
2. Incremental export never deletes or renames; such changes need Export Full MDB
   (Working Copy).
3. A hand-written `PA_PRICING` object keeps its articles: a generated relation is
   not bound to an article that already has another relation object.
4. Code schemes generated for new articles can be edited only after an export
   and reopen.
5. A template that still holds a sample package (the Seating templates) is treated
   as an existing product, not as a template.
6. Exported files have not been checked in pCon.
7. Linking PDM structure into an opened MDB can add an unreferenced value table.
8. Opening another MDB, or Clear in Repository, asks for confirmation before
   discarding a modified working copy. Cancel keeps the current workspace; Discard
   proceeds. Opening another MDB checks again after asynchronous loading if the
   working copy changed while the new MDB was loading. Save the project before
   choosing Discard if those changes need to be retained.
9. Projects saved before 2027-01-01's serialization fix do not hold article
   short / long texts, MDB class types or text languages beyond DE/EN/FR/NL.
   They are not recovered on reopen; do not run Fill Missing Texts on such a
   project, as it would create article texts from the article names.
10. "Add to the loaded PDM data" does not load option dependencies or Order Code
    formats for the added products.
11. XOCD is exported from the MDB working copy in every module, including the
    archived Development workflow.
