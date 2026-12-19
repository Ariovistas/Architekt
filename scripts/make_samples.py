#!/usr/bin/env python3
"""Regenerate samples/: one design file per template, plus a deliberately flawed design.

    python scripts/make_samples.py

The flawed design ("needs-review") is the three-tier AWS template with common review mistakes
added on purpose, so the studio and `architekt validate` have something real to flag. Every
address is from private or documentation ranges; nothing here describes a real system.
"""
from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path

from architekt import interchange
from architekt.service import Studio
from architekt.templates import list_templates

ROOT = Path(__file__).resolve().parents[1] / "samples"


def dump(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> None:
    studio = Studio(tempfile.mkdtemp(prefix="architekt-samples-"))
    out = ROOT / "designs"
    out.mkdir(parents=True, exist_ok=True)
    for t in list_templates():
        p = studio.create_project(t["title"], t["id"])
        rev = studio.store.get_revision(p["head_revision"])
        doc = interchange.export_design(p, rev, rev["catalog_digest"])
        doc.pop("revision")  # sample files carry no machine-specific IDs or digests
        dump(out / f"{t['id']}.design.json", doc)
        if t["id"] == "aws-three-tier":
            base = doc
    flawed = copy.deepcopy(base)
    flawed["title"] = "Shop network (needs review)"
    g = flawed["graph"]
    by = {n["name"]: n for n in g["nodes"]}
    by["data-b"]["properties"]["cidr"] = by["data-a"]["properties"]["cidr"]          # NET-003 overlap
    by["web-sg"]["properties"]["ingress"].append(                                    # SEC-002 open SSH
        {"source": "0.0.0.0/0", "protocol": "tcp", "port": 22, "description": "temporary admin access"})
    by["app-sg"]["properties"]["ingress"].append(                                    # SEC-008 wide range
        {"source": "10.50.0.0/16", "protocol": "tcp", "port": "1024-65535", "description": ""})
    by["app-b"]["properties"]["zone"] = by["app-a"]["properties"]["zone"]           # PLACE-002 no spread
    dump(out / "needs-review.design.json", flawed)
    print(f"wrote {len(list(out.glob('*.json')))} design files to {out}")


if __name__ == "__main__":
    main()
