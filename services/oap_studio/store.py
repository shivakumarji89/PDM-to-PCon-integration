"""JSON persistence of an ``OapProject`` (D7: JSON only, location chosen by the user)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from models.oap_studio.model import (SCHEMA_VERSION, AliasEntry, ArticleBinding, ArticleUid, LanguageSettings,
                                     MetatypeKey, OapArticle, OapProject, OapType, OcdKey, OverlapResolution,
                                     SourceKind, VarCodeType, uid_for)


class ProjectFormatError(ValueError):
    """The file is not a valid OAP Studio project."""


_TOP = {"schema_version", "project_id", "name", "description", "oap_manufacturer", "oap_series", "articles",
        "types", "languages", "aliases", "overlap_resolutions"}


def to_dict(p: OapProject) -> dict:
    arts = []
    for a in sorted(p.articles.values(), key=lambda a: a.uid.value):
        k = a.key
        key = ({"manufacturer": k.manufacturer, "series": k.series, "article_nr": k.article_nr, "dataset": k.dataset}
               if isinstance(k, OcdKey) else
               {"manufacturer": k.manufacturer, "series": k.series, "metatype_id": k.metatype_id,
                "series_dir": k.series_dir})
        arts.append({"uid": a.uid.value, "source": a.source.value, "key": key, "label": a.label,
                     "fingerprint": a.fingerprint, "covered_article_nrs": sorted(a.covered_article_nrs)})
    return {
        "schema_version": p.schema_version, "project_id": p.project_id, "name": p.name,
        "description": p.description, "oap_manufacturer": p.oap_manufacturer, "oap_series": p.oap_series,
        "articles": arts,
        "types": [{"name": t.name, "oam_classes": list(t.oam_classes),
                   "bindings": [{"article": b.article.value, "var_type": b.var_type.value, "variant": b.variant}
                                for b in t.bindings]} for t in p.types],
        "languages": {"languages": list(p.languages.languages), "update_mode": p.languages.update_mode},
        "aliases": [vars(a).copy() for a in p.aliases],
        "overlap_resolutions": [{"ocd_article": r.ocd_article.value, "metatype_article": r.metatype_article.value,
                                 "owner": r.owner.value} for r in p.overlap_resolutions],
    }


def _strict(data: dict, allowed: set[str], where: str) -> None:
    extra = set(data) - allowed
    if extra:
        raise ProjectFormatError(f"Unknown field(s) in {where}: {', '.join(sorted(extra))}")


def from_dict(data: dict) -> OapProject:
    try:
        if not isinstance(data, dict):
            raise ProjectFormatError("Project file must contain a JSON object.")
        _strict(data, _TOP, "project")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ProjectFormatError(f"Unsupported schema_version {data.get('schema_version')!r}.")
        p = OapProject(project_id=data["project_id"], name=data["name"], description=data.get("description", ""),
                       oap_manufacturer=data.get("oap_manufacturer", ""), oap_series=data.get("oap_series", ""))
        for a in data.get("articles", []):
            _strict(a, {"uid", "source", "key", "label", "fingerprint", "covered_article_nrs"}, "article")
            kind = SourceKind(a["source"])
            key = OcdKey(**a["key"]) if kind is SourceKind.OCD else MetatypeKey(**a["key"])
            if uid_for(key).value != a["uid"]:
                raise ProjectFormatError(f"Article uid {a['uid']} does not match its key.")
            if ArticleUid(a["uid"]) in p.articles:
                raise ProjectFormatError(f"Article {a['uid']} appears twice (OAP-ART-DUP).")
            p.articles[ArticleUid(a["uid"])] = OapArticle(
                ArticleUid(a["uid"]), kind, key, a.get("label", ""), a.get("fingerprint", ""),
                frozenset(a.get("covered_article_nrs", ())))
        for t in data.get("types", []):
            _strict(t, {"name", "bindings", "oam_classes"}, "type")
            item = OapType(t["name"], oam_classes=list(t.get("oam_classes", [])))
            for b in t.get("bindings", []):
                _strict(b, {"article", "var_type", "variant"}, "binding")
                item.bindings.append(ArticleBinding(ArticleUid(b["article"]), VarCodeType(b["var_type"]),
                                                    b.get("variant", "")))
            p.types.append(item)
        lang = data.get("languages", {})
        p.languages = LanguageSettings(tuple(lang.get("languages", ())), lang.get("update_mode", "CreateMissing"))
        p.aliases = [AliasEntry(**a) for a in data.get("aliases", [])]
        p.overlap_resolutions = [OverlapResolution(ArticleUid(r["ocd_article"]), ArticleUid(r["metatype_article"]),
                                                   SourceKind(r["owner"])) for r in data.get("overlap_resolutions", [])]
        return p
    except ProjectFormatError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise ProjectFormatError(f"Invalid project file: {exc}") from exc


def save(project: OapProject, path: str | Path) -> None:
    """Atomic write (temp file in the same folder, then replace)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(to_dict(project), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(path: str | Path) -> OapProject:
    try:
        return from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except json.JSONDecodeError as exc:
        raise ProjectFormatError(f"Not valid JSON: {exc}") from exc
