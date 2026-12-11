"""Engineering text service.

Derives and maintains the snapshot's OCD text blocks (``tCOMd_Text`` rows). The
Text workflow authors one :class:`~models.text_block.TextBlock` per article
(short/long), property and property value, keyed by the same text-block naming
the Class Creation workspace uses. Read/derive + edit only - no database writes.
"""
from __future__ import annotations

from models.article import Article
from models.snapshot import Snapshot
from models.text_block import TextBlock
from models.property_value import normalize_value_code
from services.base_service import BaseService
from services.engineering.class_naming import OPTION, class_kind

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

def option_value_english(value, order_code: str | None = None) -> str:
    """Format an option value's English label with supplier and order codes.

    Supplier code is optional. An order code is required for the extended form;
    otherwise retain the source value text unchanged.
    """
    label = str(getattr(value, "value", "") or "").strip()
    order_code = normalize_value_code(order_code if order_code is not None else getattr(value, "code", ""))
    if not label or not order_code:
        return label
    supplier_code = str(getattr(value, "supplier_code", "") or "").strip()
    supplier = f" ({supplier_code})" if supplier_code else ""
    return f"{label}{supplier} - {order_code}"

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
        if not snapshot.text_blocks:
            snapshot.text_blocks = self.build_text_blocks(snapshot)
        return snapshot.text_blocks

    def ensure_artshort_block(self, snapshot: Snapshot | None, key: str,
                              candidates=(), seed: bool = True) -> TextBlock | None:
        """The artshort block for the canonical Base Article ``key``, created when missing.

        An existing block with blank English is filled from ``candidates`` (the PDM-derived
        texts of the line items under that base, in priority order; the first non-blank wins).
        Existing English text is never overwritten and nothing is invented: with no candidate
        the block stays blank. ``seed=False`` leaves a deliberately cleared block alone."""
        key = str(key or "").strip()
        if snapshot is None or not key:
            return None
        blocks = self.ensure_text_blocks(snapshot)
        block = next((b for b in blocks if b.type_code == "artshort"
                      and b.name.strip().casefold() == key.casefold()), None)
        if block is None:
            block = TextBlock(name=key, type_code="artshort", en="")
            blocks.append(block)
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
        by_key = {(b.type_code, b.name.casefold()): b for b in existing}
        legacy_types = {
            "option": "property",
            "optionvalue": "propvalue",
        }
        generated_blocks = self.build_text_blocks(snapshot)
        # Existing option-value blocks may still contain the old raw English
        # label. Upgrade only that untouched source default; preserve authored
        # English and every non-English translation.
        option_value_defaults = {}
        for option in (getattr(snapshot, "options", []) or []):
            option_key = text_block_name(option.name)
            for value in (getattr(option, "values", []) or []):
                code = normalize_value_code(getattr(value, "code", ""))
                if code:
                    option_value_defaults[("optionvalue", f"{option_key}_{code}".casefold())] = (
                        str(getattr(value, "value", "") or "").strip(),
                        option_value_english(value),
                    )
        resolved = self.context.engineering_class_service.resolve_config_codes(snapshot)
        option_source_ids = {
            str(getattr(assignment, "property_id", "") or "")
            for engineering_class in (getattr(getattr(snapshot, "engineering", None), "classes", []) or [])
            if class_kind(getattr(engineering_class, "name", "")) == OPTION
            for assignment in (getattr(engineering_class, "properties", []) or [])
            if str(getattr(assignment, "property_id", "") or "")
        }
        for prop in (getattr(snapshot, "properties", []) or []):
            if str(prop.id) not in option_source_ids:
                continue
            prop_key = text_block_name(prop.name)
            codes = resolved.get(str(prop.id), {})
            for value in (getattr(prop, "values", []) or []):
                code = normalize_value_code(
                    (value.code or "").strip() or codes.get(str(value.id), "")
                )
                if code:
                    option_value_defaults[("optionvalue", f"{prop_key}_{code}".casefold())] = (
                        str(getattr(value, "value", "") or "").strip(),
                        option_value_english(value, code),
                    )

        for generated in generated_blocks:
            key = (generated.type_code, generated.name.casefold())
            block = by_key.get(key)
            if block is not None and generated.type_code == "optionvalue":
                raw_default, formatted_default = option_value_defaults.get(
                    (generated.type_code, generated.name.casefold()), ("", generated.en)
                )
                if raw_default and block.get_language("en").strip() == raw_default:
                    block.set_language("en", formatted_default)
            if block is None and generated.type_code in legacy_types:
                legacy_key = (legacy_types[generated.type_code], generated.name.casefold())
                block = by_key.pop(legacy_key, None)
                if block is not None:
                    block.type_code = generated.type_code
                    by_key[key] = block
            if block is None:
                block = generated
                existing.append(block)
                by_key[key] = block
        snapshot.text_blocks = existing
        return existing

    def rebuild_text_blocks(self, snapshot: Snapshot) -> list[TextBlock]:
        """Derive text blocks from the snapshot's articles, properties and
        property values. Deterministic and de-duplicated by (type_code, name)."""
        blocks: list[TextBlock] = []
        seen: set[tuple[str, str]] = set()
        by_key: dict[tuple[str, str], TextBlock] = {}

        def add(type_code: str, name: str, en: str) -> None:
            if not name:
                return
            key = (type_code, name)
            if key in seen:
                # A base shared by several line items: a blank first member must not hide the
                # real text of a later one (article text only; never overwrites existing text).
                if en and type_code in ("artshort", "artlong"):
                    first = by_key[key]
                    if not first.en:
                        first.en = en
                return
            seen.add(key)
            block = TextBlock(name=name, type_code=type_code, en=en or "")
            by_key[key] = block
            blocks.append(block)

        articles: dict[str, Article] = {
            str(a.id): a for a in snapshot.articles if a.id is not None
        }

        # Article short/long text, keyed by the article's base (reduced) code.
        for family in snapshot.engineering.families:
            for member in family.members:
                article = articles.get(str(member.article_id))
                code = member.reduced_article or (article.code if article else "")
                short = member.short_description or (
                    self.context.product_type_name(article.product_id)
                    if article is not None else ""
                ) or (article.description if article else "")
                long_text = member.long_description or (
                    self.context.product_type_name(article.product_id)
                    if article is not None
                    else ""
                ) or (article.name if article else "")
                add("artshort", code, short)
                add("artlong", code, long_text)

        # Property + property-value text. A value's text block is keyed by
        # ``<Property>_<code>`` (e.g. ``LegStyle_T``), using the value's own
        # order code or, for configuration values, the resolved code.
        resolved = self.context.engineering_class_service.resolve_config_codes(snapshot)
        option_source_ids = {
            str(getattr(assignment, "property_id", "") or "")
            for engineering_class in (getattr(getattr(snapshot, "engineering", None), "classes", []) or [])
            if class_kind(getattr(engineering_class, "name", "")) == OPTION
            for assignment in (getattr(engineering_class, "properties", []) or [])
            if str(getattr(assignment, "property_id", "") or "")
        }
        for prop in snapshot.properties:
            prop_key = text_block_name(prop.name)
            is_option = str(prop.id) in option_source_ids
            parent_type = "option" if is_option else "property"
            value_type = "optionvalue" if is_option else "propvalue"
            add(parent_type, prop_key, prop.name)
            codes = resolved.get(str(prop.id), {})
            for value in prop.values:
                code = normalize_value_code(
                    (value.code or "").strip() or codes.get(str(value.id), "")
                )
                if code:
                    english = option_value_english(value, code) if is_option else value.value
                    add(value_type, f"{prop_key}_{code}", english)

        # Option + option-value text (options carry their own order codes).
        for option in snapshot.options:
            opt_key = text_block_name(option.name)
            add("option", opt_key, option.name)
            for value in getattr(option, "values", []):
                code = normalize_value_code(value.code)
                if code:
                    add("optionvalue", f"{opt_key}_{code}", option_value_english(value))

        return blocks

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

