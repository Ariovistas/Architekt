import json
from pathlib import Path

import pytest

from architekt import cost, scenarios
from architekt.errors import InvalidInput
from architekt.service import default_rate_card
from conftest import graph, node, template_graph

ROOT = Path(__file__).resolve().parents[1]


def run(parse, catalog, doc):
    return scenarios.run_all(parse(doc), catalog)


def test_concept_template_zone_loss(parse, catalog):
    r = run(parse, catalog, template_graph("conceptual-redundant-service"))
    a = {x["name"]: x["state"] for x in r["results"][0]["affected"]}
    assert r["results"][0]["scenario"]["name"] == "Lose zone us-east-1a"
    assert a["orders-db"] == "DOWN" and a["app-2"] == "DOWN" and a["checkout"] == "DOWN"
    assert a["edge-lb"] == "UNKNOWN"          # unplaced: never silently UP
    assert r["results"][0]["capacity"][0]["status"] == "INSUFFICIENT"
    b = r["results"][1]
    assert b["capacity"][0]["available"] == "50"
    assert r["baseline"]["capacity"][0]["status"] == "SUFFICIENT"


def _oracle(nodes, reqs, removed):
    """Recursive reference evaluation over UP/DOWN/UNKNOWN."""
    memo = {}

    def state(n):
        if n in memo:
            return memo[n]
        if n in removed:
            memo[n] = "DOWN"
            return "DOWN"
        out = "UP"
        for members, k in reqs.get(n, []):
            st = [state(m) for m in members]
            up, unk = st.count("UP"), st.count("UNKNOWN")
            g = "UP" if up >= k else ("DOWN" if up + unk < k else "UNKNOWN")
            if g == "DOWN":
                out = "DOWN"
            elif g == "UNKNOWN" and out == "UP":
                out = "UNKNOWN"
        memo[n] = out
        return out
    return {n: state(n) for n in nodes}


@pytest.mark.parametrize("seed", range(30))
def test_k_of_n_matches_oracle(parse, catalog, seed):
    import random
    rng = random.Random(seed)
    ns = [node("generic.service", f"s{i}") for i in range(7)]
    ids = [n["id"] for n in ns]
    reqs, docs = {}, []
    for i in range(1, 7):                      # DAG: depend only on lower indices
        members = rng.sample(ids[:i], rng.randint(1, i))
        k = rng.randint(1, len(members))
        reqs.setdefault(ids[i], []).append((members, k))
        docs.append({"id": f"00000000-0000-4000-8000-{i:012d}", "node": ids[i], "members": members, "k": k})
    removed = set(rng.sample(ids, rng.randint(0, 3)))
    doc = graph(ns, requirements=docs, scenarios=[{"id": "00000000-0000-4000-9000-000000000001", "name": "x",
                                                  "removed_nodes": sorted(removed), "removed_domains": []}])
    r = run(parse, catalog, doc)
    expected = _oracle(ids, reqs, removed)
    assert r["results"][0]["states"] == expected


def _card(**over):
    doc = {"schema_version": 1, "id": "t", "currency": "USD", "effective_at": "2026-01-01", "source": "test",
           "illustrative": True, "rates": [{"provider": "generic", "sku": "app.medium", "unit": "hour", "rate": "0.10"}]}
    doc.update(over)
    return cost.parse_rate_card(doc)


def _assume(*lines):
    return cost.parse_assumptions({"schema_version": 1, "lines": list(lines)})


def test_exact_decimal_arithmetic(parse, catalog):
    g = parse(graph([node("generic.service", "app")]))
    r = cost.estimate(g, catalog, _assume({"key": "app", "node": "app", "category": "compute", "sku": "app.medium",
                                           "count": 2, "quantity": 100, "unit": "hour"}), _card())
    assert r["known_subtotal"] == "20.00" and r["complete"]


def test_missing_rate_is_not_zero(parse, catalog):
    g = parse(graph([node("generic.service", "app")]))
    r = cost.estimate(g, catalog, _assume({"key": "x", "node": "app", "category": "compute", "sku": "nope",
                                           "quantity": 10, "unit": "hour"}), _card())
    assert not r["complete"] and r["missing_lines"] == ["x"] and r["lines"][0]["status"] == "MISSING_RATE"


def test_currency_mismatch(parse, catalog):
    g = parse(graph([node("generic.service", "app")]))
    card = _card(rates=[{"provider": "generic", "sku": "app.medium", "unit": "hour", "rate": "1", "currency": "EUR"}])
    r = cost.estimate(g, catalog, _assume({"key": "x", "node": "app", "category": "compute", "sku": "app.medium",
                                           "quantity": 1, "unit": "hour"}), card)
    assert r["lines"][0]["status"] == "CURRENCY_MISMATCH" and not r["complete"]


def test_unit_conversion_day_to_hour(parse, catalog):
    g = parse(graph([node("generic.service", "app")]))
    r = cost.estimate(g, catalog, _assume({"key": "x", "node": "app", "category": "compute", "sku": "app.medium",
                                           "quantity": 1, "unit": "day"}), _card())
    assert r["known_subtotal"] == "2.40"


def test_traffic_needs_direction():
    with pytest.raises(InvalidInput):
        _assume({"key": "egress", "category": "traffic", "sku": "x", "quantity": 1, "unit": "GB"})


def test_float_rates_rejected():
    with pytest.raises(InvalidInput):
        _card(rates=[{"provider": "generic", "sku": "a", "unit": "hour", "rate": 0.1}])


def test_example_assumptions_against_concept(parse, catalog):
    doc = json.loads((ROOT / "examples" / "checkout-month.assumptions.json").read_text())
    g = parse(template_graph("conceptual-redundant-service"))
    r = cost.estimate(g, catalog, cost.parse_assumptions(doc), cost.parse_rate_card(default_rate_card()))
    assert r["known_subtotal"] == "374.40" and r["missing_lines"] == ["internet egress"]
