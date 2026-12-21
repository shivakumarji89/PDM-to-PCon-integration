# XOCD export parity with the ProductStudio incremental MDB export

Reference: the incremental Export MDB workflow (`workflow_mdb_export_service`). XOCD follows it wherever
the XOCD 4.3.2 specification can represent the same data.

## Rules XOCD follows
- **Identity**: Program / Program_ID / SeriesID come from `ProductIdentity` (Product Workflow GroupCode);
  `XocdExportService.export_program(snapshot)` is the one program key (also used by the price registry).
- **Class names**: validated with `check_class_names` (OFML identifier, <= 50 characters, unique
  case-insensitively). Invalid names block the export; names are never renamed or suffixed.
- **Relations**: source set is `ensure_relation_objects` (imported, authored and edited generated relations are
  kept). `RelName` is the entry name (`entry_name_of`). An entry name holds one body: the same relation shared
  by several objects is written once, the same name with a different body blocks the export.
  `RelObjID` keeps the imported MDB id; generated objects take the lowest free number. Property rows are not
  linked to relation objects (the incremental export never writes `Property.RelObjID`).
- **Text**: a TextID is written only when that text is exported.
- **Prices**: `xocd_pricelists.csv` / `xocd_price.csv` are written whenever price records apply; zero and
  non-finite prices are skipped; stale price bases block the export. Both files are omitted only when no price
  applies and none has to be cleared (spec 3.10, footnote 14).
- **Package write**: all files are staged and swapped in together; any failure restores the previous package.
- **Stale value tables**: `<Program>_*_tbl.csv` of this series that the export no longer produces are removed
  (`XocdExportResult.removed`); the publish flow schedules the versioned ones with `svn delete` and commits them
  with the normal publish.

## Deliberately empty outputs (missing source data)
`xocd_classification.csv` (spec 3.15, ECLASS/UNSPSC), `xocd_propertygroup.csv` and
`xocd_article2propgroup.csv` (spec 3.6) are written empty. The Workbench holds no classification data and no
property groups. The MDB `__MK_METADATA__` grouping rows encode **product-range membership** and must not be
converted into property groups. These files are filled only once a genuine source exists.

## Publishing notes
- The first export after this change rewrites every `RelObjID` of a series to the imported MDB ids (one-time
  diff); later exports keep them.
- Class names that were previously renamed on export (leading digit stays a warning, illegal characters are
  now an error) must be corrected at the source.
