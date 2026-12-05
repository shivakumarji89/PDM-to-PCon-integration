"""Order Code first, sliced fallback second - property value resolution.

Priority (never reversed):

1. **Order Code** (primary). A property resolves only when PDM's own metadata proves it:
   ``Attribute.OrderCodeFormatKey`` is a token of the product's
   ``ProductRange.OrderCodeFormatString``; the article number's tail (the text after the
   first ``.``) parses *uniquely* against that token sequence; the code extracted for the
   token equals exactly one PDM ``AttributeValue.OrderCodeValue``; value codes are complete and
   unique; and, where PDM links the article to its values, the link agrees. Any doubt fails.
2. **Sliced fallback.** A property that Order Code cannot prove stays with the existing
   slicing decode (``EngineeringClassService.resolve_config_codes``) when that decode covers
   every one of its values.
3. **Needs Review.** Everything else, with the reason.

Decisions use ids, keys, codes and the format string only - never property names. Inferred
(sliced) codes are never treated as proof of Order Code resolution. Pure and read-only: nothing
here changes the snapshot. Options are parsed only as evidence for token positions; they are
never resolved here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping

from models.property_value import CODE_SOURCE_MASK, CODE_SOURCE_ORDER_CODE
from services.engineering.article_value_links import (
    carried_value_ids, products_with_article_links,
)

METHOD_ORDER_CODE = "Order Code"
METHOD_SLICED = "Sliced fallback"
METHOD_REVIEW = "Needs Review"

_TOKEN = re.compile(r"\{[^{}]+\}")


@dataclass
class PropertyResolution:
    property_id: str
    name: str                      # display only - never used to decide anything
    method: str
    reason: str
    token: str = ""
    articles_checked: int = 0
    # article id -> resolved PDM value id (Order Code method only)
    value_by_article: dict[str, str] = field(default_factory=dict)
    # value id -> description (Order Code method only)
    value_names: dict[str, str] = field(default_factory=dict)

    @property
    def is_order_code(self) -> bool:
        return self.method == METHOD_ORDER_CODE


def format_tokens(fmt: str) -> list[str] | None:
    """Tokens of an ``OrderCodeFormatString`` in order, or None when it holds anything but
    tokens (literal text would shift positions, so it is not parsed)."""
    fmt = (fmt or "").strip()
    if not fmt:
        return None
    tokens = _TOKEN.findall(fmt)
    if not tokens or _TOKEN.sub("", fmt).strip():
        return None
    return tokens


def article_tail(code: str) -> str | None:
    """The part of an article number after its first ``.`` (the order-code tail)."""
    code = (code or "").strip()
    if "." not in code:
        return None
    return code.split(".", 1)[1]


def parse_tail(tail: str, token_codes: list[list[str]]) -> tuple[int, list[str | None] | None]:
    """Parse ``tail`` against the token sequence. Each token consumes exactly one of its codes
    or nothing (an article need not carry every token).

    -> ``(number of full parses capped at 2, the parse when there is exactly one)``. Each
    parse entry is the consumed code, or None when the token is absent."""
    n = len(token_codes)
    ordered = [sorted({c for c in codes if c}, key=lambda c: (-len(c), c)) for codes in token_codes]
    memo: dict[tuple[int, int], int] = {}

    def ways(i: int, pos: int) -> int:
        if i == n:
            return 1 if pos == len(tail) else 0
        key = (i, pos)
        if key in memo:
            return memo[key]
        total = ways(i + 1, pos)
        for c in ordered[i]:
            if total >= 2:
                break
            if tail.startswith(c, pos):
                total += ways(i + 1, pos + len(c))
        memo[key] = min(total, 2)
        return memo[key]

    count = ways(0, 0)
    if count != 1:
        return count, None
    out: list[str | None] = []
    pos = 0
    for i in range(n):
        if ways(i + 1, pos) > 0:
            out.append(None)
            continue
        for c in ordered[i]:
            if tail.startswith(c, pos) and ways(i + 1, pos + len(c)) > 0:
                out.append(c)
                pos += len(c)
                break
    return 1, out


class _Failures:
    """Per-property failure collector: first reason wins, with a count."""

    def __init__(self) -> None:
        self.first: str = ""
        self.count = 0

    def add(self, reason: str) -> None:
        self.count += 1
        if not self.first:
            self.first = reason

    def text(self) -> str:
        return self.first + (f" (+{self.count - 1} more)" if self.count > 1 else "")


def _property_gate(prop) -> str:
    """Property-level conditions. '' when they all hold, else the reason."""
    key = (getattr(prop, "code", "") or "").strip()
    if not key:
        return "No OrderCodeFormatKey on the property"
    if not _TOKEN.fullmatch(key):
        return f"OrderCodeFormatKey '{key}' is not a {{TOKEN}}"
    values = list(prop.values)
    if not values:
        return "Property has no PDM values loaded"
    codes = [(v.code or "").strip() for v in values]
    missing = sum(1 for c in codes if not c)
    if missing:
        return f"{missing} of {len(values)} value(s) have no PDM Order Code"
    # Provenance: only a genuine PDM OrderCodeValue may prove an Order Code resolution.
    mask = sum(1 for v in values if v.code_source == CODE_SOURCE_MASK)
    if mask:
        return (f"{mask} of {len(values)} value code(s) come from ProductMaskValue, "
                "not a genuine PDM Order Code")
    unknown = sum(1 for v in values if v.code_source != CODE_SOURCE_ORDER_CODE)
    if unknown:
        return (f"Code provenance not recorded for {unknown} of {len(values)} value(s) "
                "(snapshot saved before provenance capture) - reload from PDM")
    dup = sorted({c for c in codes if codes.count(c) > 1})
    if dup:
        return f"Duplicate value Order Codes within the property: {', '.join(dup[:5])}"
    if any(not str(v.id or "").strip() for v in values):
        return "A value has no PDM value id"
    return ""


def resolve_properties(
    snapshot, sliced_codes: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, PropertyResolution]:
    """Resolve every Attribute property of the snapshot. -> ``{property_id: PropertyResolution}``.

    ``sliced_codes`` is the existing slicing decode (``{property_id: {value_id: code}}``). When
    it is None the slicing decode is treated as unavailable, so a property Order Code cannot
    prove is Needs Review rather than Sliced fallback."""
    props = [p for p in (snapshot.properties or []) if str(p.id or "").strip()]
    options = list(snapshot.options or [])
    articles = list(snapshot.articles or [])
    apv = snapshot.article_property_value_ids or {}
    ppv = snapshot.product_property_value_ids or {}
    pov = snapshot.product_option_value_ids or {}
    formats = getattr(snapshot, "product_order_code_format", None) or {}

    prop_of_value = {str(v.id): str(p.id) for p in props for v in p.values}
    opt_of_value = {str(v.id): str(o.id) for o in options for v in o.values}
    prop_by_id = {str(p.id): p for p in props}
    opt_by_id = {str(o.id): o for o in options}
    keys_prop: dict[str, list[str]] = {}
    for p in props:
        k = (p.code or "").strip()
        if k:
            keys_prop.setdefault(k, []).append(str(p.id))
    keys_opt: dict[str, list[str]] = {}
    for o in options:
        k = (o.code or "").strip()
        if k:
            keys_opt.setdefault(k, []).append(str(o.id))

    articles_by_product: dict[str, list] = {}
    for a in articles:
        articles_by_product.setdefault(str(getattr(a, "product_id", "") or ""), []).append(a)
    linked_products = products_with_article_links(articles, apv)

    # property id -> products that carry it (product menu), or None = unknown menu
    carrying: dict[str, set[str]] = {str(p.id): set() for p in props}
    have_menu = bool(ppv)
    for prod, vids in ppv.items():
        for vid in vids:
            pid = prop_of_value.get(str(vid))
            if pid:
                carrying[pid].add(str(prod))

    gate = {str(p.id): _property_gate(p) for p in props}
    fails = {str(p.id): _Failures() for p in props}
    accepted: dict[str, dict[str, str]] = {str(p.id): {} for p in props}
    checked = {str(p.id): 0 for p in props}
    extracted_any = {str(p.id): False for p in props}

    def product_candidates(product: str, key: str) -> tuple[list[str], list[str]]:
        """Attribute / Option ids with this key that the product carries."""
        if have_menu or pov:
            a_ids = [pid for pid in keys_prop.get(key, ()) if str(product) in carrying.get(pid, ())]
            carried_opts = {opt_of_value.get(str(v)) for v in (pov.get(product) or [])}
            o_ids = [oid for oid in keys_opt.get(key, ()) if oid in carried_opts]
            if a_ids or o_ids or have_menu:
                return a_ids, o_ids
        return list(keys_prop.get(key, ())), list(keys_opt.get(key, ()))

    for product, prod_articles in articles_by_product.items():
        # Properties whose product menu includes this product (or all, if no menu exists).
        in_scope = [pid for pid in prop_by_id
                    if not gate[pid] and (not have_menu or product in carrying[pid])]
        if not in_scope:
            continue
        fmt = (formats.get(product) or "").strip()
        tokens = format_tokens(fmt) if fmt else None
        if not fmt:
            for pid in in_scope:
                fails[pid].add(f"Product {product} has no ProductRange OrderCodeFormatString loaded"
                               + ("" if formats else " (snapshot has no Order Code format data - "
                                                     "reload from PDM)"))
            continue
        if tokens is None:
            for pid in in_scope:
                fails[pid].add(f"Format string '{fmt}' is not a plain token sequence")
            continue
        # Token candidates + the codes the parse may consume at each token.
        candidates: dict[str, tuple[list[str], list[str]]] = {}
        token_codes: list[list[str]] = []
        for tok in tokens:
            if tok not in candidates:
                candidates[tok] = product_candidates(product, tok)
            a_ids, o_ids = candidates[tok]
            codes: list[str] = []
            for pid in a_ids:
                codes += [(v.code or "").strip() for v in prop_by_id[pid].values]
            for oid in o_ids:
                codes += [(v.code or "").strip() for v in opt_by_id[oid].values]
            token_codes.append(codes)

        eligible: list[str] = []
        for pid in in_scope:
            key = (prop_by_id[pid].code or "").strip()
            if tokens.count(key) == 0:
                fails[pid].add(f"Token {key} is not in the ProductRange format '{fmt}'")
            elif tokens.count(key) > 1:
                fails[pid].add(f"Token {key} appears more than once in the format '{fmt}'")
            else:
                a_ids, o_ids = candidates[key]
                if len(a_ids) + len(o_ids) != 1 or a_ids != [pid]:
                    fails[pid].add(f"Token {key} is shared by {len(a_ids) + len(o_ids)} "
                                   "properties/options carried by the product")
                else:
                    eligible.append(pid)
        if not eligible:
            continue

        parsed_cache: dict[str, tuple[int, list | None]] = {}
        for art in prod_articles:
            aid = str(art.id)
            tail = article_tail(getattr(art, "code", ""))
            if tail is None:
                for pid in eligible:
                    fails[pid].add(f"Article {art.code} has no '.' - no order-code tail to read")
                continue
            if tail not in parsed_cache:
                parsed_cache[tail] = parse_tail(tail, token_codes)
            count, parse = parsed_cache[tail]
            if parse is None:
                reason = ("is ambiguous" if count > 1 else "does not fit the format")
                for pid in eligible:
                    fails[pid].add(f"Article {art.code} tail '{tail}' {reason} '{fmt}'")
                continue
            by_token = dict(zip(tokens, parse))
            carried, _fb = carried_value_ids(aid, product, apv, ppv, linked_products)
            linked = product in linked_products
            for pid in eligible:
                prop = prop_by_id[pid]
                key = prop.code.strip()
                checked[pid] += 1
                code = by_token.get(key)
                value_ids = {str(v.id) for v in prop.values}
                if code is None:
                    if linked and value_ids & {str(v) for v in carried}:
                        fails[pid].add(f"Article {art.code}: no code for {key} in the number "
                                       "but PDM links a value")
                    continue
                matches = [v for v in prop.values if (v.code or "").strip() == code]
                if len(matches) != 1:
                    fails[pid].add(f"Article {art.code}: code '{code}' matches "
                                   f"{len(matches)} values of the property")
                    continue
                vid = str(matches[0].id)
                if linked:
                    linked_here = value_ids & {str(v) for v in carried}
                    if linked_here != {vid}:
                        fails[pid].add(f"Article {art.code}: Order Code gives value {vid} but PDM "
                                       f"links {sorted(linked_here) or 'none'}")
                        continue
                extracted_any[pid] = True
                accepted[pid][aid] = vid

    result: dict[str, PropertyResolution] = {}
    for p in props:
        pid = str(p.id)
        key = (p.code or "").strip()
        if gate[pid]:
            reason = gate[pid]
        elif fails[pid].count:
            reason = fails[pid].text()
        elif not extracted_any[pid]:
            reason = (f"No article carries a code for {key}" if checked[pid]
                      else "No article of a product carrying the property was available")
        else:
            reason = ""
        if not reason:
            names = {str(v.id): v.value for v in p.values}
            used = set(accepted[pid].values())
            result[pid] = PropertyResolution(
                pid, p.name or "", METHOD_ORDER_CODE,
                f"{key} read from the article number: {len(accepted[pid])} of "
                f"{checked[pid]} article(s) carry it, each code matched exactly one PDM value",
                token=key, articles_checked=checked[pid],
                value_by_article=dict(accepted[pid]),
                value_names={v: names[v] for v in used if v in names})
            continue
        sliced = (sliced_codes or {}).get(pid) or {}
        values = list(p.values)
        if sliced_codes is not None and values and all(str(v.id) in sliced for v in values):
            result[pid] = PropertyResolution(
                pid, p.name or "", METHOD_SLICED,
                f"Order Code not usable ({reason}); sliced decode covers all {len(values)} value(s)",
                token=key, articles_checked=checked[pid])
        else:
            if sliced_codes is None:
                tail = "sliced decode not available"
            elif sliced:
                tail = f"sliced decode covers {len(sliced)} of {len(values)} value(s)"
            else:
                tail = "sliced decode has no codes for it"
            result[pid] = PropertyResolution(
                pid, p.name or "", METHOD_REVIEW,
                f"Order Code not usable ({reason}); {tail}",
                token=key, articles_checked=checked[pid])
    return result


def order_code_property_ids(resolutions: Mapping[str, PropertyResolution]) -> set[str]:
    return {pid for pid, r in resolutions.items() if r.is_order_code}
