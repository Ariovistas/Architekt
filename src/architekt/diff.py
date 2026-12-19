"""Revision comparison by stable IDs. Semantic changes and layout changes are reported separately."""

from __future__ import annotations

from typing import Any


def _flatten(prefix: str, value: Any, out: dict) -> None:
    if isinstance(value, dict) and value:
        for k in sorted(value):
            _flatten(f"{prefix}.{k}" if prefix else k, value[k], out)
    else:
        out[prefix] = value


def _changes(before: dict, after: dict) -> list[dict]:
    fb, fa = {}, {}
    _flatten("", {k: v for k, v in before.items() if k != "id"}, fb)
    _flatten("", {k: v for k, v in after.items() if k != "id"}, fa)
    return [
        {"field": k, "before": fb.get(k), "after": fa.get(k)}
        for k in sorted(set(fb) | set(fa))
        if fb.get(k) != fa.get(k)
    ]


def _diff_list(a: list[dict], b: list[dict], label_key: str | None = None) -> dict:
    ma = {x["id"]: x for x in a}
    mb = {x["id"]: x for x in b}

    def label(x: dict) -> str:
        return x.get(label_key) if label_key and x.get(label_key) else x["id"]

    return {
        "added": [{"id": i, "label": label(mb[i])} for i in sorted(set(mb) - set(ma))],
        "removed": [{"id": i, "label": label(ma[i])} for i in sorted(set(ma) - set(mb))],
        "changed": [
            {"id": i, "label": label(mb[i]), "changes": _changes(ma[i], mb[i])}
            for i in sorted(set(ma) & set(mb))
            if ma[i] != mb[i]
        ],
    }


def diff_revisions(old: dict, new: dict) -> dict:
    """``old`` and ``new`` are stored revisions (with graph, layout, hashes)."""
    ga, gb = old["graph"], new["graph"]
    semantic = {
        "nodes": _diff_list(ga.get("nodes", []), gb.get("nodes", []), "name"),
        "edges": _diff_list(ga.get("edges", []), gb.get("edges", []), "kind"),
        "requirements": _diff_list(ga.get("requirements", []), gb.get("requirements", [])),
        "scenarios": _diff_list(ga.get("scenarios", []), gb.get("scenarios", []), "name"),
    }
    pa, pb = old["layout"].get("positions", {}), new["layout"].get("positions", {})
    moved = sorted(n for n in set(pa) & set(pb) if pa[n] != pb[n])
    empty = all(not v for part in semantic.values() for v in part.values())
    return {
        "from": old["id"],
        "to": new["id"],
        "semantic_equal": old["semantic_hash"] == new["semantic_hash"],
        "semantic": semantic,
        "semantic_empty": empty,
        "layout": {"moved": moved, "equal": old["layout_hash"] == new["layout_hash"]},
        "catalog_drift": old["catalog_digest"] != new["catalog_digest"],
    }
