# Relation Objects with multiple relation entries

Mirrors the ProductStudio MDB:

```
tCOMd_PropValue.com_RelObjID ─► tCOMd_RelObj (one object, one name)
                                   └─ tCOMd_RelObjRel × N  (type, domain, order)
                                         └─ tCOMd_Relation (entry name + body)
```

## Model (`models/relation_object.py`)

`RelationObject` stays the flat persisted record and now means **one entry**:

| Field | Meaning |
|---|---|
| `name` | name of the owning Relation Object (shared by all its entries) |
| `relation_name` / `entry_name` | the entry's `tCOMd_Relation` name (derived `BA_X` from `B_X` when empty) |
| `body`, `type_code`, `domain`, `order` | the entry's relation body and `RelObjRel` metadata |
| `rel_obj_id`, `relation_id` | imported MDB identities (never discarded) |
| bindings (`value_ids`, `property_ids`, `article_*`, `base_value_ids`) | **object-level**: an entity has one `RelObjID`, so the object binds the union of its entries' bindings |

`relation_object_key(rec)` = imported `rel_obj_id`, else the case-insensitive object name.
`group_relation_objects()` returns `RelationObjectGroup`s (entries ordered by `order`, entry name).
Grouping is **never** by body. Old snapshots need no migration: they already hold one record per
entry and the new code reads the same fields (no new persisted fields).

## Naming convention (deterministic, collision-counted)

* Object: `<PREFIX>_<TARGET>` – `suggest_object_name("B", "Control Box (A) = N")` → `B_CONTROL_BOX_A_N`.
* Entry: `<default relation name>[_<PURPOSE>]` – `BA_ACCESS` + purpose `Detail A` → `BA_ACCESS_DETAIL_A`;
  no purpose → `_2`, `_3`… Taken names (case-insensitive) are skipped by counting, so a rebuild with the
  same inputs yields the same names.
* Segments are upper-cased, non-alphanumerics become `_`. Existing imported/authored names are never
  rewritten; renaming an object freezes the entry names of entries that already carry a `relation_id`.
* Entry names are unique in the package. The same entry name in several objects is allowed only
  for one identical body (one shared `tCOMd_Relation`).

## Class Creation UI (Relation Object page)

* **New** – new object with its first entry. **Add Entry** – another entry in the selected object
  (suggested name, order +10). **Remove Entry** – removes only that entry; the object's bindings move
  to a surviving entry and the object disappears only with its last entry.
* Editor: Relation Object (renames all entries), Entry name, Order, Type, Domain, Body.

## Export (`RelationMdbExportService`)

Per object: one `tCOMd_RelObj` (reuse by retained id / name); per entry: reuse-or-create the
`tCOMd_Relation` (retained id → name) and one `tCOMd_RelObjRel` keyed by object/relation/type/domain/order,
so re-export adds nothing. The object is bound to values/articles/classes once; a second *different* object
on the same entity, duplicate object names, or one entry name with two bodies fail **before** any write.
Existing links follow the attached-workspace conflict policy (preserve unless replacement is authorised).
