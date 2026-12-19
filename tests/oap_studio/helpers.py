"""Builders for the OAP Studio tests (own fixtures only; no proprietary data)."""
from __future__ import annotations

from models.oap_studio.model import MetatypeKey, OapProject, OcdKey, VarCodeType


def ocd(nr="W1", man="HM", series="LS") -> OcdKey:
    return OcdKey(man, series, nr)


def mt(mid="MT_Desk", man="hmx", series="layout_studio") -> MetatypeKey:
    return MetatypeKey(man, series, mid)


def project(**kw) -> OapProject:
    kw.setdefault("project_id", "p1")
    kw.setdefault("name", "Demo")
    kw.setdefault("oap_manufacturer", "hmx")
    kw.setdefault("oap_series", "layout_studio")
    return OapProject(**kw)


def with_type(p: OapProject, type_name: str, *keys, var=VarCodeType.NONE, variant="") -> list:
    if not any(t.name == type_name for t in p.types):
        p.add_type(type_name)
    uids = []
    for key in keys:
        art = p.articles.get(__import__("models.oap_studio.model", fromlist=["uid_for"]).uid_for(key)) or p.add_article(key)
        p.bind(type_name, art.uid, var, variant)
        uids.append(art.uid)
    return uids


def codes(report) -> list[str]:
    return report.codes()
