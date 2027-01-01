"""Engineering text service.

Derives and maintains the snapshot's OCD text blocks (``tCOMd_Text`` rows). The
Text workflow authors one :class:`~models.text_block.TextBlock` per article
(short/long), property and property value, keyed by the same text-block naming
the Class Creation workspace uses. Read/derive + edit only - no database writes.
"""
from __future__ import annotations

from functools import lru_cache
from types import SimpleNamespace

from models.article import Article
from models.snapshot import Snapshot
from models.text_block import TextBlock
from models.property_value import normalize_value_code
from services.base_service import BaseService
from services.engineering.class_naming import ATTRIBUTE, OPTION, VISUAL, class_kind

# Legacy/default language order. Repository MDB imports extend this from the
# actual ``tCOMd_Text`` columns present in the source.
LANGUAGES: tuple[str, ...] = ("de", "en", "fr", "nl")


def text_block_name(name: str) -> str:
    """Canonical MDB identifier for properties and their text blocks.

    Keep meaningful parenthetical qualifiers, remove separators/punctuation,
    and capitalize each alphanumeric word. Control box (A) becomes ControlBoxA.
    Shared by the UI and all MDB/XOCD export paths.
    """
    import re

    words = re.findall(r"[A-Za-z0-9]+", str(name or ""))
    ident = "".join(word[:1].upper() + word[1:] for word in words)
    if ident and ident[0].isdigit():
        ident = "P" + ident
    return ident

_SEPARATORS = r"\s\-\u2013\u2014,;:/|"


@lru_cache(maxsize=4096)
def _token_pattern(code: str):
    import re

    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])", re.IGNORECASE)


def _strip_code_tokens(text: str, code: str) -> str:
    """Remove whole-token, case-insensitive occurrences of ``code`` from ``text``.

    A token is bounded by anything that is not a letter or digit, so code ``12``
    never matches inside ``112`` or ``A12``.
    """
    if not code:
        return text
    return _token_pattern(code).sub(" ", text)


def _tidy_description(text: str) -> str:
    import re

    text = re.sub(r"\(\s*\)|\[\s*\]", " ", text)  # parentheses emptied by removal
    text = re.sub(rf"\s+[{_SEPARATORS}]*\s*[-\u2013\u2014]\s*[-\u2013\u2014]+", " - ", text)
    text = re.sub(r"(\s[-\u2013\u2014])(\s+[-\u2013\u2014])+(?=\s|$)", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return re.sub(rf"^[{_SEPARATORS}]+|[{_SEPARATORS}]+$", "", text)


def format_option_value_text(description, supplier_code="", option_code="") -> str:
    """Build ``CleanDescription (SupplierCode) - OptionCode``.

    PDM descriptions sometimes already embed the supplier and/or option code. Those
    exact whole-token occurrences (and their dangling separators / empty parentheses)
    are removed first, then each code is appended exactly once. The source value is
    never modified. If nothing meaningful remains, the original description is kept.
    """
    return _format_option_value_text(
        str(description or "").strip(), str(supplier_code or "").strip(), str(option_code or "").strip())


@lru_cache(maxsize=65536)
def _format_option_value_text(original: str, supplier: str, option: str) -> str:
    """Pure, memoized worker for :func:`format_option_value_text` (hot in large snapshots)."""
    if not original:
        return ""
    clean = _tidy_description(_strip_code_tokens(_strip_code_tokens(original, option), supplier))
    if not clean:
        clean = original
    if supplier:
        clean = f"{clean} ({supplier})"
    if option:
        clean = f"{clean} - {option}"
    return clean


def option_value_english(value, order_code: str | None = None) -> str:
    """Format an option value's English label with supplier and order codes.

    Without an order code the source value text is retained unchanged.
    """
    label = str(getattr(value, "value", "") or "").strip()
    order_code = normalize_value_code(order_code if order_code is not None else getattr(value, "code", ""))
    if not label or not order_code:
        return label
    return format_option_value_text(label, getattr(value, "supplier_code", ""), order_code)


class EngineeringTextService(BaseService):
    """Build and edit the active snapshot's text blocks."""

    def build_text_blocks(self, snapshot: Snapshot) -> list[TextBlock]:
        """Compatibility entry point for deriving a fresh set of text blocks.

        The canonical implementation is rebuild_text_blocks. Keep this name
        because ensure/merge workflows call it to obtain generated blocks
        before preserving any user-authored translations.
        """
        return self.rebuild_text_blocks(snapshot)

    def ensure_text_blocks(self, snapshot: Snapshot | None) -> list[TextBlock]:
        """Return the snapshot's text blocks, deriving them once if empty so
        the user's later edits are preserved across refreshes."""
        if snapshot is None:
            return []
        return self.refresh_text_blocks(snapshot)

    def begin_artshort_batch(self, snapshot: Snapshot | None):
        """Reconcile the snapshot's Text once and return a handle for batched lookups.

        ``ensure_artshort_block`` on its own re-derives the entire Text inventory on every
        call, which is O(rows x snapshot) when a table is populated row by row. Pass the
        returned handle as ``batch=`` to pay that cost once per populate.
        """
        if snapshot is None:
            return None
        blocks = self.ensure_text_blocks(snapshot)
        index = {}
        for b in blocks:
            if b.type_code == "artshort":
                index.setdefault(b.name.strip().casefold(), b)
        return {"snapshot": snapshot, "blocks": blocks, "index": index}

    def ensure_artshort_block(self, snapshot: Snapshot | None, key: str,
                              candidates=(), seed: bool = True, batch=None) -> TextBlock | None:
        """The artshort block for the canonical Base Article ``key``, created when missing.

        An existing block with blank English is filled from ``candidates`` (the PDM-derived
        texts of the line items under that base, in priority order; the first non-blank wins).
        Existing English text is never overwritten and nothing is invented: with no candidate
        the block stays blank. ``seed=False`` leaves a deliberately cleared block alone."""
        key = str(key or "").strip()
        if snapshot is None or not key:
            return None
        if batch is not None and batch.get("snapshot") is snapshot:
            blocks, index = batch["blocks"], batch["index"]
        else:
            blocks = self.ensure_text_blocks(snapshot)
            index = {b.name.strip().casefold(): b for b in reversed(blocks) if b.type_code == "artshort"}
        block = index.get(key.casefold())
        if block is None:
            block = TextBlock(name=key, type_code="artshort", en="")
            blocks.append(block)
            index[key.casefold()] = block
        if seed and not (block.get_language("en") or "").strip():
            text = next((str(c).strip() for c in candidates if c and str(c).strip()), "")
            if text:
                block.set_language("en", text)
        return block

    def refresh_text_blocks(self, snapshot: Snapshot | None) -> list[TextBlock]:
        """Merge newly-derived text keys into a saved project without losing edits.

        Existing blocks and translations are retained. Property-backed Options
        are reclassified from the legacy property/propvalue keys when the
        engineering class identifies them as Options.
        """
        if snapshot is None:
            return []
        existing = list(snapshot.text_blocks or [])
        legacy_types = {"option": "property", "optionvalue": "propvalue"}
        generated_blocks = self.build_text_blocks(snapshot)
        # Reconcile every type for which this service has a canonical generator.
        # Pricing is generated from global PriceRecord rows; without including it
        # here, deleted global-price records leave orphaned price text blocks.
        # propclass/prophint currently have no Workbench source generator (the
        # engineering models carry neither a class display label nor a property
        # hint). Preserve those imported/authored blocks until such a source exists.
        managed_types = {
            "artshort", "artlong", "property", "propvalue",
            "option", "optionvalue", "price",
        }

        def key_for(block):
            return (str(block.type_code or ""), str(block.name or "").strip().casefold())

        generated_keys = {key_for(block) for block in generated_blocks}
        keep_all = "keep_imported_texts" in (getattr(snapshot, "workflow_state", None) or {})
        retained = [
            block for block in existing
            if keep_all or block.type_code not in managed_types
            or key_for(block) in generated_keys
            or (legacy_types.get(block.type_code), key_for(block)[1]) in generated_keys
        ]
        retained_by_key = {key_for(block): block for block in retained}
        for generated in generated_blocks:
            key = key_for(generated)
            block = retained_by_key.get(key)
            if block is None and generated.type_code in legacy_types:
                legacy_key = (legacy_types[generated.type_code], key[1])
                block = retained_by_key.pop(legacy_key, None)
                if block is not None:
                    block.type_code = generated.type_code
                    retained.append(block)
                    retained_by_key[key] = block
            if block is None:
                retained.append(generated)
                retained_by_key[key] = generated
        # A surcharge price text still holding the id-only default
        # ("Surcharge 6027") is upgraded to the PDM option-name label. Only
        # languages whose value IS that default change; hand-edited or
        # translated text is preserved.
        from services.price_text_blocks import legacy_surcharge_text
        for generated in generated_blocks:
            if generated.type_code != "price":
                continue
            block = retained_by_key.get(key_for(generated))
            new_en = generated.get_language("en")
            old = legacy_surcharge_text(generated.name)
            if block is None or block is generated or not new_en or new_en == old:
                continue
            for language in {"en", "de", "fr", "nl", "it", *block.translations}:
                if (block.get_language(language) or "").strip() == old:
                    block.set_language(language, new_en)
        snapshot.text_blocks = retained
        return retained

    def rebuild_text_blocks(self, snapshot: Snapshot) -> list[TextBlock]:
        """Derive Text from canonical base articles and Class Creation assignments."""
        blocks: list[TextBlock] = []
        seen: set[tuple[str, str]] = set()
        by_key: dict[tuple[str, str], TextBlock] = {}

        def add(type_code: str, name: str, english: str) -> None:
            name = str(name or "").strip()
            if not name:
                return
            key = (type_code, name.casefold())
            if key in seen:
                if english and type_code in ("artshort", "artlong") and not by_key[key].en:
                    by_key[key].en = english
                return
            seen.add(key)
            block = TextBlock(name=name, type_code=type_code, en=english or "")
            by_key[key] = block
            blocks.append(block)

        articles = {
            str(article.id): article for article in (getattr(snapshot, "articles", []) or [])
            if getattr(article, "id", None) is not None
        }
        xocd = getattr(self.context, "xocd_export_service", None)
        has_canonical_resolver = xocd is not None and callable(
            getattr(xocd, "base_code_entries", None)
        )
        base_by_article = {}
        if has_canonical_resolver:
            base_by_article = {
                str(article_id): str(base or "").strip()
                for article_id, base in xocd.base_code_entries(snapshot)
                if str(base or "").strip()
            }
        for family in (getattr(getattr(snapshot, "engineering", None), "families", []) or []):
            for member in (getattr(family, "members", []) or []):
                article_id = str(getattr(member, "article_id", "") or "")
                article = articles.get(article_id)
                base = base_by_article.get(article_id)
                if not base and not has_canonical_resolver:
                    base = str(getattr(member, "reduced_article", "") or "").strip()
                if not base:
                    continue
                product_type = (
                    self.context.product_type_name(article.product_id)
                    if article is not None and getattr(article, "product_id", None) is not None
                    else ""
                )
                short = getattr(member, "short_description", "") or product_type or (
                    getattr(article, "description", "") if article else ""
                )
                long_text = getattr(member, "long_description", "") or product_type or (
                    getattr(article, "name", "") if article else ""
                )
                add("artshort", base, str(short or ""))
                add("artlong", base, str(long_text or ""))

        class_service = getattr(self.context, "engineering_class_service", None)
        classes = (
            class_service.get_classes(snapshot)
            if class_service is not None and callable(getattr(class_service, "get_classes", None))
            else list(getattr(getattr(snapshot, "engineering", None), "classes", []) or [])
        )
        from services.class_export_selection import is_property_exported

        source_by_id = {}
        for collection_name in ("properties", "options"):
            for source in (getattr(snapshot, collection_name, []) or []):
                source_id = str(getattr(source, "id", "") or "")
                if source_id:
                    source_by_id[source_id] = source
        source_value_index = {
            source_id: {
                str(getattr(value, "id", "") or ""): value
                for value in (getattr(source, "values", []) or [])
                if getattr(value, "id", None) is not None
            }
            for source_id, source in source_by_id.items()
        }
        for collection_name, parent_attr in (
            ("property_values", "property_id"), ("option_values", "option_id")
        ):
            for value in (getattr(snapshot, collection_name, []) or []):
                source_id = str(getattr(value, parent_attr, "") or "")
                if source_id in source_value_index:
                    source_value_index[source_id][str(getattr(value, "id", "") or "")] = value

        # Class assignments only carry the values seeded when they were created, and
        # the seeding reads Properties only: a real PDM Option (snapshot.options) is
        # assigned with no ClassValue rows at all, yet Class Creation lists its values
        # straight from the snapshot. Text must follow what Class Creation shows, so
        # in-scope source values missing from an assignment are added below.
        lazy: dict[str, object] = {}

        def option_scope_ids() -> dict[str, frozenset[str]]:
            if "scope" not in lazy:
                from services.class_creation_selection_service import build_class_creation_scope

                article_ids = {
                    str(getattr(member, "article_id", "") or "")
                    for family in (getattr(getattr(snapshot, "engineering", None), "families", []) or [])
                    for member in (getattr(family, "members", []) or [])
                } or set(articles)
                lazy["scope"] = build_class_creation_scope(snapshot, article_ids).option_value_ids
            return lazy["scope"]  # type: ignore[return-value]

        def resolved_codes() -> dict:
            if "codes" not in lazy:
                resolver = getattr(class_service, "resolve_config_codes", None)
                lazy["codes"] = resolver(snapshot) if callable(resolver) else {}
            return lazy["codes"]  # type: ignore[return-value]

        for engineering_class in classes or []:
            kind = class_kind(getattr(engineering_class, "name", ""))
            if kind not in (ATTRIBUTE, OPTION, VISUAL):
                continue
            for assignment in (getattr(engineering_class, "properties", []) or []):
                property_id = str(getattr(assignment, "property_id", "") or "")
                if property_id and not is_property_exported(snapshot, property_id):
                    continue
                source = source_by_id.get(property_id)
                property_name = str(
                    getattr(assignment, "property_name", "") or getattr(source, "name", "") or ""
                ).strip()
                parent_name = str(
                    getattr(assignment, "text_block", "") or text_block_name(property_name)
                ).strip()
                if not parent_name:
                    continue
                parent_type = "option" if kind == OPTION else "property"
                value_type = "optionvalue" if kind == OPTION else "propvalue"
                add(parent_type, parent_name, property_name)
                source_values = source_value_index.get(property_id, {})
                class_values = list(getattr(assignment, "values", []) or [])
                if kind == OPTION and source_values:
                    carried_ids = {str(getattr(v, "value_id", "") or "") for v in class_values}
                    scoped_ids = option_scope_ids().get(property_id)
                    for source_value_id, source_value in source_values.items():
                        if source_value_id in carried_ids:
                            continue
                        if scoped_ids is not None and source_value_id not in scoped_ids:
                            continue
                        class_values.append(SimpleNamespace(
                            value_id=source_value_id, code="", value="",
                            source="pdm", text_block="",
                        ))
                for class_value in class_values:
                    value_id = str(getattr(class_value, "value_id", "") or "")
                    source_value = source_values.get(value_id)
                    code = normalize_value_code(
                        str(getattr(class_value, "code", "") or "").strip()
                        or str(getattr(source_value, "code", "") or "").strip()
                        or str((resolved_codes().get(property_id) or {}).get(value_id, "") or "").strip()
                    )
                    if not code:
                        continue
                    value_name = str(
                        getattr(class_value, "text_block", "") or f"{parent_name}_{code}"
                    ).strip()
                    # ClassValue is a cached copy of the PDM label for PDM-sourced
                    # entries. Read the live snapshot value first so Text reflects the
                    # authoritative PDM snapshot after a reload. Explicitly edited or
                    # comparison-derived ClassValues remain authoritative.
                    value_source = str(getattr(class_value, "source", "pdm") or "pdm").casefold()
                    if source_value is not None and value_source == "pdm":
                        english = str(getattr(source_value, "value", "") or "")
                    else:
                        english = str(
                            getattr(class_value, "value", "") or getattr(source_value, "value", "") or ""
                        )
                    if kind == OPTION and source_value is not None and english:
                        english = format_option_value_text(
                            english, getattr(source_value, "supplier_code", ""), code
                        )
                    add(value_type, value_name, english)
        # Pricing owns global-price text blocks. Include these in the Text
        # inventory even though their labels are derived by the Pricing tool.
        from services.price_text_blocks import price_text_labels, snapshot_option_names
        option_names = snapshot_option_names(snapshot, self.context)
        for record in (getattr(snapshot, "price_records", []) or []):
            if not getattr(record, "is_global", False):
                continue
            name, english = price_text_labels(
                getattr(record, "variant_condition", ""),
                getattr(record, "product_code", ""),
                option_names,
            )
            add("price", name, english)

        return blocks

    def reload_english_from_pdm(
        self, target_blocks, pdm_snapshot: Snapshot | None
    ) -> tuple[int, int]:
        """Replace only English on target blocks using the canonical PDM text inventory.

        Matching is exact on type code and case-insensitive text name. Other
        languages and unmatched target blocks are left untouched. Returns
        (updated_count, unmatched_count).
        """
        if pdm_snapshot is None:
            raise ValueError("No PDM snapshot is loaded.")
        source_blocks = self.rebuild_text_blocks(pdm_snapshot)
        source_by_key = {
            (block.type_code, block.name.strip().casefold()): block
            for block in source_blocks
        }
        updated = 0
        unmatched = 0
        for target in target_blocks or []:
            key = (target.type_code, target.name.strip().casefold())
            source = source_by_key.get(key)
            if source is None:
                unmatched += 1
                continue
            english = source.get_language("en")
            if target.get_language("en") != english:
                target.set_language("en", english)
                updated += 1
        return updated, unmatched

    @staticmethod
    def languages_for_block(block: TextBlock | None) -> tuple[str, ...]:
        """Return all languages carried by a text block, standard languages first."""
        if block is None:
            return LANGUAGES
        extras = [lang for lang in block.translations if lang not in LANGUAGES]
        return LANGUAGES + tuple(sorted(extras))

    @classmethod
    def languages_for_blocks(cls, blocks) -> tuple[str, ...]:
        """Return the union of all languages present in the supplied blocks."""
        extras: set[str] = set()
        for block in blocks or []:
            extras.update(lang for lang in block.translations if lang not in LANGUAGES)
        return LANGUAGES + tuple(sorted(extras))

    def set_language(
        self, block: TextBlock | None, language: str, value: str
    ) -> bool:
        """Set any language carried by the active text source."""
        if block is None or not language:
            return False
        block.set_language(language, value)
        return True

    def fill_empty_from_en(self, blocks) -> int:
        """Copy each block's English into its empty other-language fields (never
        overwriting an existing translation). Returns the number of fields set."""
        filled = 0
        for block in blocks or []:
            if not block.en:
                continue
            for language in self.languages_for_block(block):
                if language == "en":
                    continue
                if not block.get_language(language):
                    block.set_language(language, block.en)
                    filled += 1
        return filled

    @staticmethod
    def is_untranslated(block: TextBlock) -> bool:
        """True when any of the four language strings is empty."""
        return any(not block.get_language(language) for language in EngineeringTextService.languages_for_block(block))

