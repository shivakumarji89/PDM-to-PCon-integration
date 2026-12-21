# MDB load -> automatic PDM snapshot

Loading an MDB workspace in Maintenance now also populates the normal PDM snapshot (and therefore the PDM
tab) from the configured PDM repository. Nothing new is stored as a snapshot type: the result is built by the
existing family builder and published through `ApplicationContext.register_pdm_snapshot`.

```
Open Workspace (MDB)  ->  register_mdb_import_snapshot        (MDB tab, never modified)
   -> MdbPdmEnrichmentService.build   (worker thread, read-only)
        1. extract_inventory(mdb)                       base code, base length, texts, scheme, B conditions
        2. PDMRepository.fetch_items_by_code_prefixes   Item.Status < 2 items starting with an MDB base code
        3. identity per item                            Item.Notes first, category master item fallback,
                                                        else unresolved (services.article_identity)
        4. PDMService.load_family_articles + load_family_details   <- the normal PDM snapshot builder
        5. [Maintenance] MaintenanceAlignmentService.prepare_pdm_scope
           EngineeringInitializationService.initialize + prewarm_article_set_validation   (as a family load)
   -> MdbPdmEnrichmentService.publish (GUI thread)      register_pdm_snapshot + set_product_registry
```

* An item belongs to the **longest MDB base code that prefixes it**; the MDB base article/length stays the
  reference. If PDM's resolved base length differs the article is reported `Base-length mismatch`; neither
  side is overwritten.
* Article statuses: Matched, Base-length mismatch, Missing in PDM, Identity unresolved, Fetch failed,
  Not checked. Every article carries an explanation; counts are in `MdbPdmReconciliation.summary` and shown by
  **PDM Report...** in the workspace.
* **Complete** retrieval -> snapshot published. **Partial/failed** -> nothing is published (the PDM tab is
  never made to look populated), the MDB stays loaded, and **Refresh PDM** retries.
* Auto-populate never replaces a PDM product the user loaded themselves; **Refresh PDM** does (after a prompt).
* Only Maintenance (and the module-less home launcher) auto-populate; Product Studio loading is unchanged.
* Pricing: Compute Prices on the PDM tab uses the standard PDM path. Notes already in the snapshot's PDM
  articles are not re-fetched (`PricingService._snapshot_item_notes`); the MDB-tab expansion
  (`_expand_mdb_items`) remains the fallback when PDM enrichment is unavailable.
* Limitations: the retrieved snapshot holds every active item of the PDM products that contain the MDB's
  articles (that is what a normal family load is), not only the MDB's articles. Long text / English / relation
  object / ODB name stay in the untouched MDB snapshot rather than being copied into the inventory entry.
