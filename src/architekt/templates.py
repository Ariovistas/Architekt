"""Starter templates and ID remapping for clones and duplicates."""

from __future__ import annotations

import copy
import uuid
from importlib import resources

from .canonical import loads_strict
from .errors import NotFound

IDS_FIELDS_LIST = ("members", "removed_nodes")


def _base():
    return resources.files("architekt") / "templates_data"


def list_templates() -> list[dict]:
    out = []
    for entry in sorted(_base().iterdir(), key=lambda p: p.name):
        if entry.name.endswith(".json"):
            doc = loads_strict(entry.read_bytes())
            out.append({k: doc[k] for k in ("id", "title", "description", "provider", "exportable")})
    return out


def load_template(template_id: str) -> dict:
    for t in list_templates():
        if t["id"] == template_id:
            return loads_strict((_base() / f"{template_id}.json").read_bytes())
    raise NotFound(f"no template named {template_id!r}")


def remap_ids(graph_doc: dict, layout: dict) -> tuple[dict, dict]:
    """Give every node, edge, requirement and scenario a fresh UUID and rewrite all references."""
    g = copy.deepcopy(graph_doc)
    mapping: dict[str, str] = {}
    for section in ("nodes", "edges", "requirements", "scenarios", "suppressions"):
        for item in g.get(section, []):
            mapping[item["id"]] = str(uuid.uuid4())
            item["id"] = mapping[item["id"]]
    for e in g.get("edges", []):
        e["source"], e["target"] = mapping[e["source"]], mapping[e["target"]]
    for r in g.get("requirements", []):
        r["node"] = mapping[r["node"]]
        r["members"] = [mapping[m] for m in r["members"]]
    for s in g.get("scenarios", []):
        s["removed_nodes"] = [mapping[m] for m in s.get("removed_nodes", [])]
    for sup in g.get("suppressions", []):
        if sup.get("node") is not None:
            sup["node"] = mapping[sup["node"]]
    positions = {mapping[k]: v for k, v in (layout or {}).get("positions", {}).items() if k in mapping}
    return g, {"positions": positions}
