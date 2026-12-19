# MK OAP Studio: common model and ID allocator (Phase 2, milestone M1) — PROPOSAL

**Date:** 2026-12-19 · **Status:** D1–D7 FINAL (section 8); M1 implemented. Sections 1–7 are the original proposal; where the implementation differs, section 9 says so.
Builds on `phase_2_data_model_and_golden_strategy.md` (IR layout, golden levels) and uses the gap-case results in `golden_reference_inventory.md` §4. Facts marked *(spec)* come from the OAP 1.6 specification, *(golden)* from the local Create OAP outputs.

## 0. Scope of milestone M1

In: the project/article/type model, source identity, internal identifiers, OAP identifier allocation, collision detection, project-level validation, the two read-only source adapters, JSON persistence, unit tests.
Out (M2 and later): interactors, actions, parameter tables, the 22 table writers, CSV formatting, the ebase adapter, any UI beyond the placeholder.

Hard constraints for every file of M1: no import of `pdm_service`, `pdm_repository`, `pyodbc`, or any writer/staged-writer module; adapters only read; nothing opens a database connection.

## 1. Proposed model classes

All in `models/oap_studio/` as frozen dataclasses unless stated. Names are final-candidate; fields in §2.

| Class | Purpose |
|---|---|
| `SourceKind` (enum: `OCD`, `METATYPE`) | where an article comes from |
| `IdNamespace` (enum: `COMMERCIAL`, `OFML`) | which manufacturer/series vocabulary a key uses |
| `OcdKey`, `MetatypeKey` | source-specific identifiers, never merged |
| `ArticleUid` | internal, project-unique, stable identifier |
| `OapArticle` | one article/metatype known to the project, with its source identity and a fingerprint |
| `VarCodeType` (enum: `NONE`, `EXPR`, `PVC`) | variant specification kind *(spec 4.1.2)* |
| `ArticleBinding` | one mapping row of a type: article + variant spec |
| `OapType` | an OAP type: bindings (any source mix), later interactors |
| `LanguageSettings` | available languages, update mode |
| `OapProject` (mutable aggregate) | everything above plus settings; JSON round-trip |
| `Finding`, `Severity`, `FindingCode` | validation result with a stable code, severity, location |
| `SourceStatus` (enum: `CURRENT`, `STALE`, `MISSING`) | state of the article in its source relative to the stored fingerprint |

Services in `services/oap_studio/` (new; none exist yet):

| Class | Purpose |
|---|---|
| `UidAllocator` | internal identifiers (§3.1) |
| `OapIdAllocator` | OAP table identifiers from names (§3.2) |
| `ProjectValidator` | project-level rules and collision detection (§4) |
| `ArticleSource` (Protocol), `OcdArticleSource`, `MetatypeArticleSource` | read-only adapters (§5) |
| `ProjectStore` | load/save JSON (atomic write; schema version) |

## 2. Field definitions

```python
class SourceKind(str, Enum):  OCD = "ocd";  METATYPE = "metatype"
class IdNamespace(str, Enum): COMMERCIAL = "commercial";  OFML = "ofml"
class VarCodeType(str, Enum): NONE = "None";  EXPR = "Expr";  PVC = "PVC"

@dataclass(frozen=True)
class OcdKey:                       # Article2Type side
    manufacturer: str               # COMMERCIAL id as in ocd_article.csv (e.g. "HM")
    series: str                     # COMMERCIAL series id (e.g. "LS")
    article_nr: str                 # base article number, case preserved
    dataset: str = ""               # which OCD data set it was read from (path/id), traceability only

@dataclass(frozen=True)
class MetatypeKey:                  # Metatype2Type side
    manufacturer: str               # OFML id (e.g. "hmx")
    series: str                     # OFML series id (e.g. "layout_studio")
    metatype_id: str                # e.g. "MT_LS_Desk"
    series_dir: str = ""            # repository location, traceability only

SourceKey = OcdKey | MetatypeKey

@dataclass(frozen=True)
class ArticleUid:  value: str       # "ocd-3f9a1c0d5b7e2a41" / "mt-..." ; see 3.1

@dataclass(frozen=True)
class OapArticle:
    uid: ArticleUid
    source: SourceKind              # always equals the key's type
    key: SourceKey
    label: str                      # display text only; never used as identity
    fingerprint: str                # sha256 of the source facts the project relied on (properties/values)
    covered_article_nrs: frozenset[str] = frozenset()   # METATYPE: concrete article numbers it spans, if the source can tell; empty = unknown

@dataclass(frozen=True)
class ArticleBinding:
    article: ArticleUid
    var_type: VarCodeType = VarCodeType.NONE
    variant: str = ""               # expression or PVC; "" for NONE (spec: ignored, tool: error if set)

@dataclass
class OapType:
    name: str                       # user name, "SE_Table"; OAP id "OAP_SE_Table" is derived
    bindings: list[ArticleBinding]  # may mix OCD and METATYPE articles
    oam_classes: list[str]          # ::man::series::Class, resolved to OCD articles on demand, not stored as articles
    # M2: interactors: list[InteractorRef]

@dataclass
class OapProject:
    schema_version: int
    oap_manufacturer: str           # oap_man, the folder the OAP data is written to
    oap_series: str                 # oap_series
    articles: dict[ArticleUid, OapArticle]
    types: list[OapType]
    languages: LanguageSettings
    manufacturer_aliases: dict[str, str]   # explicit "HM" <-> "hmx" equivalences; empty by default (§4, decision D2)
    settings: ProjectSettings       # id policy, severities overrides

class Severity(str, Enum): ERROR = "error";  WARNING = "warning";  INFO = "info"

@dataclass(frozen=True)
class Finding:
    code: str                       # stable, documented (§4)
    severity: Severity
    message: str
    where: tuple[str, ...]          # e.g. ("type:SE_Table", "binding:2") or ("article:ocd-3f9a...")
    blocking: bool                  # an ERROR with blocking=True prevents generation
```

Design rules behind the fields:

1. **Identity lives in the key, not in the label.** `OapArticle.label` is for display only.
2. **Namespaces are explicit.** OCD data uses commercial manufacturer/series ids, metatype data uses OFML ids *(golden: `HM;LS` vs `hmx;layout_studio`)*. They are never normalised silently.
3. **An article exists once per project** (`articles` is keyed by uid); types refer to it through `ArticleBinding`, so one article can be bound with several variant specs and to several types without duplicating its source identity.
4. **Everything derived is not stored**: OAP ids, table rows, grouping. The JSON file stores names, keys, bindings and settings.
5. **The model never holds a handle to a source** (no service, no connection). Adapters are passed in when an action needs source facts.

## 3. Identifier allocation strategy

Two separate allocators; internal identifiers are never written to OAP tables.

### 3.1 Internal identifiers (`UidAllocator`)

* `ArticleUid = "<ocd|mt>-" + first 16 hex of sha256(canonical_key)`.
* `canonical_key` = source kind, then the key fields NFC-normalised and case-**preserved**, joined with `\x1f`. Same source key therefore always yields the same uid (stable across sessions, merge-friendly in JSON, no counters).
* The kind prefix means an OCD and a Metatype article can never share a uid even if their texts are identical.
* **Collision rule:** the allocator keeps `uid -> canonical_key`. Same uid with the same canonical key = the same article added twice (finding `OAP-ART-DUP`). Same uid with a *different* canonical key (a 64-bit hash collision) raises `UidCollisionError`; there is no silent suffixing, because a suffix would make uids order-dependent.
* Type and other project objects are addressed by their (unique) name, not by a separate uid, in M1.

### 3.2 OAP identifiers (`OapIdAllocator`)

Rules come from the specification *(spec 3.2: ID = ASCII letters, digits, `_`, `-`; key fields must not differ only in upper/lower case; an identifier must always be used in the same spelling)* and from the observed naming *(golden)*:

| Table / role | Pattern | Example |
|---|---|---|
| Type | `OAP_<name>` | `OAP_SE_Table` |
| Interactor | `IA_<name>` | `IA_AddAttach` |
| Action | `AC_<kind>_<name>` with kind `NA, PC, PE, CO, SM, choice, call` | `AC_NA_DoNothing` |
| others | `ACH_`, `ACL_`, `CO_`, `PC_`, `PE_`, `PE_PR_`, `PE_CL_`, `DC_`, `XM_`, `MSG_`, `TXT_`, `IMG_`, `NT_`, `OB_` | `TXT_Hello` |
| MethodCall | `MC_<basename>_<method>[_<encoded args>]` | `MC_GoMetaType_getPropValue___40Width` |

Allocation steps for a user name `n` in namespace `ns` (the prefix):

1. **Validate/sanitise.** The documented policy is *strict by default*: a name containing a character outside `[A-Za-z0-9_-]` is a finding (`OAP-ID-CHARS`, ERROR) with a suggested replacement (non-ASCII transliterated, any other character to `_`). The user accepts the suggestion; the allocator does not rewrite silently. Rationale: Create OAP accepts `;`, `"`, `/`, tab, spaces and umlauts and writes them *(golden G05d)*, which violates the spec and produced mojibake for non-ASCII script literals.
2. **Derive** `ns + n`.
3. **Register** in a per-table dictionary keyed by `id.casefold()` (spec: case-only differences are forbidden in key fields). Same id, same owner = reuse (idempotent, like Create OAP reusing identical method calls). Different owner = collision (§4).
4. **Method calls** reuse the observed encoding of arguments (`@Width` to `___40Width`, class-call suffix `_s`, object arguments to a 16-hex hash); the allocator owns that encoding so the golden cases pin it.
5. **Text ids** are stored trimmed. Create OAP pads them with trailing spaces for alignment in `oap_text.csv` *(golden)*; the allocator treats that as presentation, and the reader of an existing `oap_text.csv` must trim.

Ordering is **not** the allocator's job; table ordering and banners belong to the writers in M2 and are verified against the golden outputs.

## 4. Collision handling

Every check yields a `Finding` with a stable code. `blocking` ERRORs prevent generation; the user can resolve each one in the UI by an explicit choice, never by a silent merge.

### 4.1 Within one source

| Code | Condition | Severity | Basis |
|---|---|---|---|
| `OAP-ART-DUP` | same source key added twice (same uid) | ERROR | spec: one record per primary key; the tool wrote the row twice silently (golden G05g) |
| `OAP-KEY-DUP` | two bindings with the same mapping key (manufacturer, series, article/metatype, VarType, Variant), in the same or in different types | ERROR | spec: primary key unique and Article2Type key does not include TypeID, so the same article in two types with the same variant is ambiguous (golden G05f silent) |
| `OAP-KEY-CASE` | two keys that differ only by case | ERROR | spec 3.2 fn. 11 |
| `OAP-VAR-MIX` | one article has both `EXPR` and `PVC` bindings | ERROR | spec 4.1.2 |
| `OAP-VAR-NONE2` | one article has more than one `NONE` binding | ERROR | spec 4.1.2 |
| `OAP-VAR-NONE-TEXT` | `NONE` with non-empty variant | ERROR | tool raises `InvalidTypeMapping` (golden N21); spec says "ignored" |
| `OAP-VAR-EMPTY` | `EXPR`/`PVC` with empty variant | WARNING | accepted by the tool (golden G01a A6); meaning unclear |
| `OAP-ID-DUP` | two names allocate the same OAP id in one table | ERROR | the tool raises `AlreadyAddedException` for interactor, action, type (golden G05a, b, e) |
| `OAP-ID-CASE` | OAP ids that differ only by case | ERROR | spec; tool accepts silently (golden G05c) |
| `OAP-ID-CHARS` | character outside `[A-Za-z0-9_-]` | ERROR | spec 3.2 |
| `OAP-TYPE-EMPTY` | type without bindings | WARNING | tool accepts (N01); the type is unreachable |
| `OAP-ART-NOKEY` | empty manufacturer, series or article number | ERROR | spec: obligatory fields (tool accepted N10) |
| `OAP-ART-STALE` / `OAP-ART-MISSING` | fingerprint changed / article no longer in its source | WARNING / ERROR | read-only refresh via adapter |

### 4.2 Across sources (mixed projects)

| Code | Condition | Severity | Resolution offered |
|---|---|---|---|
| `OAP-SRC-OVERLAP` | an OCD article is covered by a Metatype binding of the same type or project (`covered_article_nrs` contains its number, comparison after the alias map, §D2) | WARNING | choose the owning source; the other binding is kept but excluded from emission. The specification does not define precedence between `Article2Type` and `Metatype2Type`, so the default is to block generation until a choice is made |
| `OAP-SRC-NS` | an OCD key and a Metatype key use different manufacturer/series spellings with no alias entry and look related (case-insensitive prefix/equality of series or manufacturer) | INFO | add an alias in `manufacturer_aliases` or dismiss |
| `OAP-SRC-COVER-UNKNOWN` | a Metatype binding whose adapter cannot enumerate covered articles | INFO | overlap cannot be checked for it |
| `OAP-PROP-PARTIAL` | a property used by a type is not provided by all of its articles (any mix of sources) | WARNING | informational list per source |
| `OAP-UID-HASH` | uid hash collision (`UidCollisionError`) | ERROR | none; report as defect |

Collision **detection never changes data**: validation returns findings only; applying a resolution is a separate, explicit model operation (`exclude_binding`, `set_alias`, `rename_type`, ...).

## 5. Source adapter interfaces (read-only)

```python
class ArticleSource(Protocol):
    kind: SourceKind
    namespace: IdNamespace

    def available_series(self) -> Sequence[SeriesRef]: ...
    def list_articles(self, series: SeriesRef) -> Iterable[SourceArticle]: ...   # SourceArticle: key, label, fingerprint, covered_article_nrs
    def get_article(self, key: SourceKey) -> SourceArticle | None: ...           # None = MISSING
    def properties(self, key: SourceKey) -> Sequence[PropertyView]: ...           # key, labels{lang}, class, values, editable
    def oam_class_articles(self, fq_class: str, series: SeriesRef) -> frozenset[str]: ...   # OCD only; METATYPE returns empty
```

* `OcdArticleSource(catalogue: OcdCatalogueService, loader: OcdCsvLoader)`: wraps `services/ocd_engine` (`list_articles`, `build_article_model` -> `PropertyDef`/`ValueDef`). `namespace = COMMERCIAL`. Reads the series' OCD CSV data only.
* `MetatypeArticleSource(service: MetatypeArticleService)`: wraps `services/metatype` (`reconcile` -> `ArticleReconciliation`, `ArticleRow.identity`) and the series inspection. `namespace = OFML`. `covered_article_nrs` filled when the series' article table lists them.
* Both receive their collaborators in the constructor (no global lookups) and expose **no write method**. Enforced by tests (§6): module-import guard, method-name guard, and a run against a read-only copy of the data whose mtime and hashes must not change.
* **`FakeArticleSource`** (test double, committed) lets the validator and model be tested without OCD/Metatype data.
* No adapter caches across calls in M1; fingerprints are computed from what the adapter returns.

## 6. Unit test plan

All tests are pure Python (no Qt), run in about 5 s, live in `tests/oap_studio/`, and use only our own fixtures. No proprietary data and no `OAP_GOLDEN_DIR`.

| File | Cases (approx.) | Covers |
|---|---|---|
| `test_model_basic.py` | 12 | dataclass invariants; `source` equals key type; frozen; construction errors |
| `test_uid_allocator.py` | 10 | determinism; NFC; case preserved; kind prefix; duplicate detection; simulated hash collision raises |
| `test_oap_id_allocator.py` | 24 | prefix table; reuse is idempotent; case-only collision; invalid characters with suggestions (umlaut, `;`, `"`, `/`, tab, trailing space); method-call encoding from the golden examples (`@Width`, `@Arg1,400`, object-hash); text ids trimmed |
| `test_validator_single_source.py` | 22 | every §4.1 code, positive and negative; severities; stable ordering |
| `test_validator_mixed.py` | 14 | OCD-only, Metatype-only and mixed projects; `OAP-SRC-OVERLAP`, alias map, unknown cover, same article under both sources, namespaces |
| `test_project_json.py` | 10 | round-trip equality; schema version; unknown-field rejection; atomic write; no absolute paths of source trees except as traceability |
| `test_sources_ocd.py` | 8 | against a small synthetic OCD CSV set in `tmp_path`: list, get, properties, fingerprint stability, MISSING |
| `test_sources_metatype.py` | 8 | against a synthetic series folder: same set |
| `test_sources_readonly.py` | 6 | import guard (no `pdm_*`, `pyodbc`, writers), no write-ish method names, hashes and mtimes unchanged after use, no socket/db call (monkeypatched `pyodbc.connect` raises) |
| `test_golden_variants.py` | 6 | validator results match the observed tool results where the tool was correct (`OAP-VAR-NONE-TEXT` = N21) and differ where the tool was lax (documented, parametrised from a table in the test, no golden files needed) |

About 120 tests. The golden comparison tests (L0/L1) start in M2 with the writers.

Exit criteria for M1: the above green in isolation and combined with the existing module and navigation tests; no new import of any PDM module (checked by `test_sources_readonly`); `OapProject` JSON round-trips for OCD-only, Metatype-only and mixed fixtures.

## 7. Decisions needed from you

| # | Question | Recommendation |
|---|---|---|
| D1 | OAP ids with characters outside `[A-Za-z0-9_-]`: block (strict) or auto-sanitise? | Block with a suggested replacement (spec-conform; avoids the tool's mojibake and silent `;` quoting) |
| D2 | Alias map between commercial and OFML manufacturer/series (`HM`/`hmx`): maintained by the user per project, or derived from a source? | User-maintained map, empty by default; nothing derived silently |
| D3 | OCD and Metatype binding both cover the same article: block until the user picks an owner, or emit both? | Block (the spec defines no precedence) |
| D4 | Same article in two types with different variant specs (PVC/Expr): allow? | Allow when the specs are of one kind and do not collide by key; add an INFO that overlaps cannot be proven absent |
| D5 | Case-only differences in OAP ids: ERROR (spec) or WARNING (tool accepts)? | ERROR |
| D6 | Package location: `models/oap_studio/` and `services/oap_studio/` as in the earlier design, plus `tests/oap_studio/` | As proposed |
| D7 | Persistence: JSON project file only, location chosen by the user | As proposed |


## 8. Final decisions D1–D7 (2026-12-19)

| # | Decision | Rationale |
|---|---|---|
| D1 | **Block** OAP ids with characters outside `[A-Za-z0-9_-]` (also empty names and leading/trailing whitespace). Finding `OAP-ID-CHARS`, ERROR, blocking, with a *suggested* replacement. Names are never rewritten or registered when illegal. | Spec 3.2. Create OAP accepted `;`, `"`, `/`, tab and umlauts and mangled non-ASCII (golden G05d). Silent rewriting would break the link to the source name. |
| D2 | **Explicit alias map**: `AliasEntry(commercial_manufacturer, commercial_series, ofml_manufacturer, ofml_series, note)`, user-maintained, empty by default. Both sides are stored verbatim. Never inferred. Checks: `OAP-ALIAS-DUP` (a commercial or OFML pair in more than one entry, case-insensitive, ERROR), `OAP-ALIAS-INVALID` (empty part, ERROR), `OAP-ALIAS-MISSING` (mixed project, pair of one source has no alias and does not equal a pair of the other source, WARNING). | The golden data shows `HM;LS` against `hmx;layout_studio`: the vocabularies differ and no rule derives one from the other. Missing aliases make overlap undetectable, so they are reported, but a project that really has no overlap must stay generatable. |
| D3 | **Block** while an OCD article and a Metatype article describe the same article (`OAP-SRC-OVERLAP`, ERROR, blocking). Overlap = manufacturer/series equal (case-insensitive) or aliased, and (identifier equal case-insensitively, or the OCD number is in the Metatype article's `covered_article_nrs`). Resolved only by `OapProject.resolve_overlap(ocd, metatype, owner)`, stored in the project and reported as INFO `OAP-SRC-OVERLAP-RESOLVED`. No default precedence. | The spec defines no precedence between `Article2Type` and `Metatype2Type`. |
| D4 | **Allow** the same article in several types when the bindings do not collide: identical (article, kind, variant) is `OAP-KEY-DUP`; Expr+PVC on one article is `OAP-VAR-MIX`; a second `None` binding is `OAP-VAR-NONE2` (all ERROR, evaluated across all types because the mapping tables are global). INFO `OAP-VAR-MULTI-TYPE` reminds that overlap of variant expressions cannot be proven absent. | Safest option that stays within the spec rules (4.1.2) without forbidding legitimate multi-type use. |
| D5 | Case-only differences are **ERROR**: `OAP-ID-CASE` (OAP ids), `OAP-KEY-CASE` (source keys within one source). | Spec 3.2; the tool accepted them silently (G05c). |
| D6 | Packages `models/oap_studio/`, `services/oap_studio/`, `tests/oap_studio/` (no `ui/` code in M1). | Matches the existing models/services/tests layout; keeps the module independent of Workbench pages. |
| D7 | **JSON only**, schema version 1, strict (unknown fields rejected), atomic write, location chosen by the user. Derived data (OAP ids, rows) is not stored. | Diff-able, no database, no PDM; schema version allows migration. |

## 9. Implementation notes: differences from sections 1–6

* `OapProject` carries `project_id`, `name`, `description`; `ProjectSettings` was dropped (YAGNI); `manufacturer_aliases: dict` became `aliases: list[AliasEntry]`; `overlap_resolutions` added.
* Duplicate articles are rejected at `add_article` (`DuplicateArticleError`, `OAP-ART-DUP`) and by the JSON loader, instead of by a validator pass.
* `ArticleSource` has `list_articles(manufacturer, series)` and `get_article(key)`; `properties()` and `oam_class_articles()` are deferred to M2 (they are needed only by interactors and OAM expansion). M1 fingerprints cover identity and label only.
* `MetatypeArticleSource` fills `covered_article_nrs` with nothing (unknown), because the Metatype article table does not list concrete OCD articles; `OAP-SRC-COVER-UNKNOWN` (INFO) reports this. Its `MetatypeKey.metatype_id` is the article identifier of the Metatype module's article identity (`ArticleRow.identity[2]`).
* Deferred to M2: method-call id encoding (`MC_...`), `OAP-PROP-PARTIAL`, `OAP-SRC-NS` (replaced by `OAP-ALIAS-MISSING`), interactors and all table writers.
* Added codes: `OAP-BIND-UNKNOWN`, `OAP-PROJECT-INCOMPLETE`, `OAP-RES-STALE`, `OAP-SRC-OVERLAP-RESOLVED`, `OAP-VAR-MULTI-TYPE`, `OAP-ALIAS-*`.
* Tests: 152 in `tests/oap_studio/` (pure Python; the adapter tests use the synthetic OCD fixture of `tests/ocd_engine` and the Metatype test helpers).
