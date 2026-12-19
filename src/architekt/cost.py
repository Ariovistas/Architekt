"""Cost assumptions and rate cards.

All money is ``Decimal``. A line is ``count * quantity (converted to the rate's unit) * rate``.
Lines without a usable rate are listed as missing; they are never priced as zero, so an incomplete
estimate always says it is incomplete. Rounding happens only for display.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from .canonical import digest
from .catalog import Catalog
from .errors import InvalidInput
from .graph import Graph, normalise_number

# Explicit unit conversions (from line unit -> rate unit). Nothing else is guessed.
CONVERSIONS: dict[tuple[str, str], Decimal] = {
    ("day", "hour"): Decimal(24),
    ("TB", "GB"): Decimal(1000),
    ("TB-month", "GB-month"): Decimal(1000),
}
UNITS = {"hour", "day", "GB", "TB", "GB-month", "TB-month", "request-million", "unit"}
CATEGORIES = {"fixed", "compute", "storage", "traffic", "requests"}
CENT = Decimal("0.01")


def _dec(value: Any, path: str, *, allow_int: bool = True) -> Decimal:
    if isinstance(value, (bool, float)):
        raise InvalidInput("use a decimal string, not a binary float", path=path)
    if isinstance(value, int) and not allow_int:
        raise InvalidInput("use a decimal string", path=path)
    d = normalise_number(value)
    if d is None or d < 0:
        raise InvalidInput("must be a non-negative decimal number", path=path)
    return d


def parse_rate_card(doc: Any) -> dict:
    if not isinstance(doc, dict):
        raise InvalidInput("rate card must be an object", path="$")
    for key in ("schema_version", "id", "currency", "effective_at", "source", "illustrative", "rates"):
        if key not in doc:
            raise InvalidInput(f"rate card is missing {key!r}", path=f"$.{key}")
    if doc["schema_version"] != 1:
        raise InvalidInput("unsupported rate card schema_version", path="$.schema_version")
    if not isinstance(doc["currency"], str) or not re.fullmatch(r"[A-Z]{3}", doc["currency"]):
        raise InvalidInput("currency must be a 3-letter code", path="$.currency")
    if not isinstance(doc["illustrative"], bool):
        raise InvalidInput("illustrative must be true or false", path="$.illustrative")
    rates = []
    seen = set()
    for i, r in enumerate(doc["rates"]):
        p = f"$.rates[{i}]"
        if not isinstance(r, dict):
            raise InvalidInput("rate must be an object", path=p)
        unknown = set(r) - {"provider", "sku", "region", "unit", "rate", "currency", "note"}
        if unknown:
            raise InvalidInput(f"unknown rate fields {sorted(unknown)}", path=p)
        if r.get("unit") not in UNITS:
            raise InvalidInput(f"unit must be one of {sorted(UNITS)}", path=p + ".unit")
        region = r.get("region", "*")
        key = (r.get("provider"), r.get("sku"), region, r["unit"])
        if key in seen:
            raise InvalidInput("duplicate rate for the same provider, SKU, region and unit", path=p)
        seen.add(key)
        rates.append({
            "provider": r.get("provider"), "sku": r.get("sku"), "region": region, "unit": r["unit"],
            "rate": _dec(r.get("rate"), p + ".rate"), "currency": r.get("currency", doc["currency"]),
        })
    return {**{k: doc[k] for k in ("id", "currency", "effective_at", "source", "illustrative")},
            "rates": rates, "digest": digest(doc)}


def parse_assumptions(doc: Any) -> dict:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1:
        raise InvalidInput("assumptions need schema_version 1", path="$")
    lines = []
    keys = set()
    for i, ln in enumerate(doc.get("lines", [])):
        p = f"$.lines[{i}]"
        if not isinstance(ln, dict):
            raise InvalidInput("line must be an object", path=p)
        unknown = set(ln) - {"key", "node", "category", "sku", "count", "quantity", "unit", "direction", "note"}
        if unknown:
            raise InvalidInput(f"unknown line fields {sorted(unknown)}", path=p)
        key = ln.get("key")
        if not isinstance(key, str) or not key or key in keys:
            raise InvalidInput("each line needs a unique key", path=p + ".key")
        keys.add(key)
        if ln.get("category") not in CATEGORIES:
            raise InvalidInput(f"category must be one of {sorted(CATEGORIES)}", path=p + ".category")
        if ln.get("unit") not in UNITS:
            raise InvalidInput(f"unit must be one of {sorted(UNITS)}", path=p + ".unit")
        if ln["category"] == "traffic" and ln.get("direction") not in ("in", "out", "internal"):
            raise InvalidInput("traffic lines must state direction: in, out or internal", path=p + ".direction")
        lines.append({
            "key": key, "node": ln.get("node"), "category": ln["category"], "sku": ln.get("sku"),
            "count": _dec(ln.get("count", 1), p + ".count"), "quantity": _dec(ln.get("quantity"), p + ".quantity"),
            "unit": ln["unit"], "direction": ln.get("direction"),
        })
    return {"name": doc.get("name", "assumptions"), "period": doc.get("period", "month"), "lines": lines, "digest": digest(doc)}


def _node_region(graph: Graph, catalog: Catalog, nid: str) -> str | None:
    region = graph.inherited(nid, "region")
    if isinstance(region, str):
        return region
    zone = graph.inherited(nid, "zone")
    node = graph.nodes[nid]
    if isinstance(zone, str):
        return catalog.zone_region(node.provider, zone)
    return None


def resolve_node(graph: Graph, ref) -> str | None:
    """A line may name a component by UUID or by its unique name (names survive template cloning)."""
    if not isinstance(ref, str):
        return None
    if ref in graph.nodes:
        return ref
    hits = [n for n, node in graph.nodes.items() if node.name == ref]
    return hits[0] if len(hits) == 1 else None


def money(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_EVEN))


def estimate(graph: Graph, catalog: Catalog, assumptions: dict, card: dict) -> dict:
    rows = []
    known = Decimal(0)
    for ln in assumptions["lines"]:
        row = {"key": ln["key"], "node": ln["node"], "category": ln["category"], "sku": ln["sku"],
               "count": str(ln["count"]), "quantity": str(ln["quantity"]), "unit": ln["unit"]}
        nid = resolve_node(graph, ln["node"])
        if nid is None:
            row.update(status="UNKNOWN_NODE", note="the line names a component that is not in this design (or the name is not unique)")
            rows.append(row)
            continue
        node = graph.nodes[nid]
        row["name"] = node.name
        if catalog.kind(node.kind) is None:
            row.update(status="UNSUPPORTED", note=f"{node.kind} is not in the catalog")
            rows.append(row)
            continue
        region = _node_region(graph, catalog, nid)
        cands = [r for r in card["rates"] if r["provider"] == node.provider and r["sku"] == ln["sku"]]
        exact = [r for r in cands if r["region"] == region]
        pool = exact or [r for r in cands if r["region"] == "*"]
        if not pool:
            row.update(status="MISSING_RATE", note=f"no rate for {node.provider} {ln['sku']} in {region or 'an unknown region'}")
            rows.append(row)
            continue
        if len(pool) > 1:
            usable = [r for r in pool if r["unit"] == ln["unit"] or (ln["unit"], r["unit"]) in CONVERSIONS]
            if len(usable) != 1:
                row.update(status="AMBIGUOUS_RATE", note="more than one rate matches; refine the rate card")
                rows.append(row)
                continue
            pool = usable
        rate = pool[0]
        if rate["currency"] != card["currency"]:
            row.update(status="CURRENCY_MISMATCH", note=f"rate is in {rate['currency']}, estimate is in {card['currency']}; no conversion is done")
            rows.append(row)
            continue
        if rate["unit"] == ln["unit"]:
            factor = Decimal(1)
        elif (ln["unit"], rate["unit"]) in CONVERSIONS:
            factor = CONVERSIONS[(ln["unit"], rate["unit"])]
        else:
            row.update(status="UNIT_MISMATCH", note=f"line is in {ln['unit']} but the rate is per {rate['unit']}")
            rows.append(row)
            continue
        amount = ln["count"] * ln["quantity"] * factor * rate["rate"]
        known += amount
        row.update(status="PRICED", rate=str(rate["rate"]), rate_unit=rate["unit"], rate_region=rate["region"],
                   amount_exact=str(amount), amount=money(amount), note="")
        rows.append(row)
    missing = [r for r in rows if r["status"] != "PRICED"]
    return {
        "kind": "cost",
        "semantic_hash": graph.semantic_hash(),
        "currency": card["currency"],
        "period": assumptions["period"],
        "rate_card": {k: card[k] for k in ("id", "effective_at", "source", "illustrative", "digest")},
        "assumptions": {"name": assumptions["name"], "digest": assumptions["digest"]},
        "lines": rows,
        "known_subtotal_exact": str(known),
        "known_subtotal": money(known),
        "complete": not missing,
        "missing_lines": [r["key"] for r in missing],
        "note": ("Illustrative sample rates. " if card["illustrative"] else "")
        + "Estimate excludes taxes, tiers, discounts and anything not modelled. It is not a bill.",
    }


def compare(a: dict, b: dict) -> dict:
    """Compare two estimates made with the same rate card and currency, line by line."""
    if a["currency"] != b["currency"] or a["rate_card"]["digest"] != b["rate_card"]["digest"]:
        raise InvalidInput("estimates use different rate cards or currencies and cannot be compared", code="not_comparable")
    la = {r["key"]: r for r in a["lines"]}
    lb = {r["key"]: r for r in b["lines"]}
    aligned, unaligned = [], []
    delta = Decimal(0)
    for key in sorted(set(la) | set(lb)):
        ra, rb = la.get(key), lb.get(key)
        if ra and rb and ra["status"] == "PRICED" and rb["status"] == "PRICED":
            d = Decimal(rb["amount_exact"]) - Decimal(ra["amount_exact"])
            delta += d
            aligned.append({"key": key, "a": ra["amount"], "b": rb["amount"], "delta": money(d)})
        else:
            unaligned.append({"key": key, "a": ra["status"] if ra else "ABSENT", "b": rb["status"] if rb else "ABSENT"})
    both_complete = a["complete"] and b["complete"] and not unaligned
    return {
        "currency": a["currency"],
        "aligned": aligned,
        "aligned_delta": money(delta),
        "unaligned": unaligned,
        "conclusive": both_complete,
        "note": "Delta covers aligned priced lines only." + ("" if both_complete else
                " At least one side is incomplete, so neither design can be called cheaper overall."),
    }
