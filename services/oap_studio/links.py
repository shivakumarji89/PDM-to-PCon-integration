"""OCD <-> Metatype relationships shown to the user, read-only.

Only relationships the data states are reported:

* a Metatype covers the article numbers listed for it in ``go_articles`` (authoritative);
* an OCD article's OFML class comes from the ``oam_article2ofml`` table (authoritative);
* an OCD article and a Metatype's covered article number are **the same article** when their manufacturer/series
  are the same pair, or an explicit user-maintained ``AliasEntry`` maps one to the other - the very rule the project
  validator uses for ``OAP-SRC-OVERLAP`` - and the article number is identical.

Nothing is inferred from similar names. Without an alias the relationship is reported as "not established", never
guessed. Nothing is assigned or modified: owning an overlap is still the user's explicit ``resolve_overlap``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from models.oap_studio.model import AliasEntry, MetatypeKey, OcdKey, SourceKey, SourceKind


@dataclass(frozen=True)
class SourceLink:
    relation: str                  # "same-article" | "oam-class" | "covers" | "not-established" | "unavailable"
    text: str
    target: SourceKey | None = None
    basis: str = ""


def _fold(*parts: str) -> tuple[str, ...]:
    return tuple(p.casefold() for p in parts)


def alias_partners(pair: tuple[str, str], aliases: Iterable[AliasEntry], side: SourceKind) -> list[tuple[str, str]]:
    """Manufacturer/series pairs of the *other* source that are the same as ``pair`` (identical pair, or alias)."""
    out: list[tuple[str, str]] = [pair]
    for a in aliases:
        if side is SourceKind.OCD and _fold(a.commercial_manufacturer, a.commercial_series) == _fold(*pair):
            out.append((a.ofml_manufacturer, a.ofml_series))
        elif side is SourceKind.METATYPE and _fold(a.ofml_manufacturer, a.ofml_series) == _fold(*pair):
            out.append((a.commercial_manufacturer, a.commercial_series))
    return list(dict.fromkeys(out))


def links_of_metatype(key: MetatypeKey, covered: Iterable[str], hub, aliases: Iterable[AliasEntry]) -> list[SourceLink]:
    covered = sorted(set(covered), key=str.casefold)
    links: list[SourceLink] = []
    pair = (key.manufacturer, key.series)
    ocd = hub.ocd
    if covered:
        links.append(SourceLink("covers", f"Covers {len(covered)} article number(s) (go_articles): "
                                + ", ".join(covered[:8]) + (" …" if len(covered) > 8 else ""),
                                basis="go_articles"))
    if ocd is None:
        links.append(SourceLink("unavailable", "OCD is not connected, so OCD articles cannot be related."))
        return links
    partners = alias_partners(pair, aliases, SourceKind.METATYPE)
    wanted = {c.casefold() for c in covered}
    matched: set[str] = set()
    for man, series in partners:
        try:
            listed = ocd.list_articles(man, series)
        except Exception:                                                   # noqa: BLE001 - unknown pair is simply empty
            listed = []
        for art in listed:
            if art.key.article_nr.casefold() in wanted:
                matched.add(art.key.article_nr.casefold())
                links.append(SourceLink("same-article", f"OCD article {art.key.manufacturer}/{art.key.series}/"
                                        f"{art.key.article_nr} is covered by this Metatype", art.key,
                                        "same manufacturer/series or explicit alias; identical article number"))
    if len(partners) == 1:
        links.append(SourceLink("not-established", "No alias maps this manufacturer/series to an OCD series; "
                                "no OCD relationship is asserted (add one in Types → aliases)."))
    elif covered and not matched:
        links.append(SourceLink("not-established", "None of the covered article numbers is an OCD article of the "
                                "aliased series."))
    return links


def links_of_ocd(key: OcdKey, hub, aliases: Iterable[AliasEntry]) -> list[SourceLink]:
    links: list[SourceLink] = []
    ocd = hub.ocd
    if ocd is not None:
        classes = ocd.oam_classes_of(key)
        for cls in classes:
            links.append(SourceLink("oam-class", f"OFML class {cls} (OAM)", basis="oam_article2ofml"))
    mt = hub.metatype
    if mt is None:
        links.append(SourceLink("unavailable", "Metatype is not connected, so Metatype articles cannot be related."))
        return links
    partners = alias_partners((key.manufacturer, key.series), aliases, SourceKind.OCD)
    found = False
    for man, series in partners:
        try:
            listed = mt.list_articles(man, series)
        except Exception:                                                   # noqa: BLE001
            continue
        for art in listed:
            if key.article_nr.casefold() in {c.casefold() for c in art.covered_article_nrs}:
                found = True
                links.append(SourceLink("same-article", f"Covered by Metatype {art.key.manufacturer}/{art.key.series}/"
                                        f"{art.key.metatype_id}", art.key,
                                        "same manufacturer/series or explicit alias; listed in go_articles"))
    if len(partners) == 1:
        links.append(SourceLink("not-established", "No alias maps this manufacturer/series to a Metatype series; "
                                "no Metatype relationship is asserted (add one in Types → aliases)."))
    elif not found:
        links.append(SourceLink("not-established", "No Metatype of the aliased series covers this article."))
    return links


def links_of(key: SourceKey, covered: Iterable[str], hub, aliases: Iterable[AliasEntry]) -> list[SourceLink]:
    if isinstance(key, MetatypeKey):
        return links_of_metatype(key, covered, hub, aliases)
    return links_of_ocd(key, hub, aliases)
