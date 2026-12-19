"""Availability and failure scenarios.

A scenario removes failure domains (zones) or named components. States propagate through the
k-of-n dependency groups in topological order, with three outcomes: UP, DOWN and UNKNOWN. The
result says which design paths survive. It is never turned into an uptime percentage or an SLA.
"""

from __future__ import annotations

from decimal import Decimal

from .catalog import Catalog
from .errors import InvalidInput
from .graph import Graph, Scenario, normalise_number
from .validation import dependency_order, failure_domain

UP, DOWN, UNKNOWN = "UP", "DOWN", "UNKNOWN"


def _group_state(states: dict[str, str], members: tuple[str, ...], k: int) -> str:
    up = sum(1 for m in members if states[m] == UP)
    unknown = sum(1 for m in members if states[m] == UNKNOWN)
    if up >= k:
        return UP
    if up + unknown < k:
        return DOWN
    return UNKNOWN


def region_of(graph: Graph, catalog: Catalog, nid: str) -> str | None:
    """Region of a component: its own or inherited ``region``, else the region of its zone."""
    region = graph.inherited(nid, "region")
    if isinstance(region, str) and region:
        return region
    zone = graph.inherited(nid, "zone")
    if isinstance(zone, str) and zone:
        node = graph.nodes[nid]
        return catalog.zone_region(node.provider, zone) or catalog.zone_region_any(zone)
    return None


def all_regions(catalog: Catalog) -> set[str]:
    return {r for regions in catalog.regions.values() for r in regions}


def _removed(graph: Graph, catalog: Catalog, nid: str, scenario: Scenario) -> tuple[bool, str | None, bool]:
    """Return (removed, reason, placement_unknown)."""
    for cand in [nid, *graph.ancestors(nid)]:
        if cand in scenario.removed_nodes:
            why = "removed by the scenario" if cand == nid else f"its container {graph.nodes[cand].name} was removed"
            return True, why, False
    kind, zone = failure_domain(graph, catalog, nid)
    if kind == "zonal" and zone in scenario.removed_domains:
        return True, f"it is in zone {zone}, which the scenario removes", False
    regions_removed = [d for d in scenario.removed_domains if d in all_regions(catalog)]
    if regions_removed:
        region = region_of(graph, catalog, nid)
        if region in regions_removed:
            return True, f"it is in region {region}, which the scenario removes", False
        if region is None and kind != "scoped":
            return False, None, True
    return False, None, kind == "unplaced" and bool(scenario.removed_domains)


def evaluate(graph: Graph, catalog: Catalog, scenario: Scenario) -> dict:
    order, cyclic = dependency_order(graph)
    if cyclic:
        raise InvalidInput("dependency cycle; fix DEP-001 before running scenarios", code="dependency_cycle")
    reqs_by_node: dict[str, list] = {}
    for r in sorted(graph.requirements, key=lambda r: r.id):
        reqs_by_node.setdefault(r.node, []).append(r)
    states: dict[str, str] = {}
    reasons: dict[str, str] = {}
    direct: set[str] = set()
    for nid in order:
        removed, why, unplaced = _removed(graph, catalog, nid, scenario)
        if removed:
            states[nid], reasons[nid] = DOWN, why or ""
            direct.add(nid)
            continue
        state, why_parts = UP, []
        for r in reqs_by_node.get(nid, []):
            gs = _group_state(states, r.members, r.k)
            up = [graph.nodes[m].name for m in r.members if states[m] == UP]
            if gs == DOWN:
                why_parts.append(f"needs {r.k} of {len(r.members)} ({', '.join(graph.nodes[m].name for m in r.members)}) but only {len(up)} up")
                state = DOWN
            elif gs == UNKNOWN and state != DOWN:
                why_parts.append(f"needs {r.k} of {len(r.members)}; some members are UNKNOWN")
                state = UNKNOWN
        if state == UP and unplaced:
            state = UNKNOWN
            why_parts.append("no zone is modelled, so the zone loss may or may not affect it")
        states[nid] = state
        reasons[nid] = "; ".join(why_parts)

    capacity = []
    for r in sorted(graph.requirements, key=lambda r: r.id):
        if r.capacity_needed is None:
            continue
        row = {"requirement": r.id, "node": r.node, "needed": str(r.capacity_needed)}
        if r.routing != "load_balanced":
            row.update(status=UNKNOWN, available=None, note="capacity is only summed when a routing assumption (load_balanced) is declared")
        else:
            total, missing, unknown = Decimal(0), [], []
            for m in r.members:
                if states[m] == UNKNOWN:
                    unknown.append(m)
                elif states[m] == UP:
                    cap = normalise_number(graph.nodes[m].properties.get("capacity_units"))
                    if cap is None:
                        missing.append(m)
                    else:
                        total += cap
            if missing:
                row.update(status=UNKNOWN, available=str(total), note="surviving members without capacity_units: "
                           + ", ".join(graph.nodes[m].name for m in missing))
            elif total >= r.capacity_needed:
                row.update(status="SUFFICIENT", available=str(total), note="")
            elif unknown:
                row.update(status=UNKNOWN, available=str(total), note="some members are UNKNOWN")
            else:
                row.update(status="INSUFFICIENT", available=str(total), note="")
        capacity.append(row)

    # Root causes: walk DOWN members back to the components the scenario removed directly.
    causes: dict[str, list[str]] = {}

    def trace(n: str, seen: frozenset) -> set[str]:
        if n in direct:
            return {n}
        found: set[str] = set()
        for r in reqs_by_node.get(n, []):
            for m in r.members:
                if states[m] == DOWN and m not in seen:
                    found |= trace(m, seen | {m})
        return found

    for n in graph.nodes:
        if states[n] == DOWN and n not in direct:
            causes[n] = sorted(trace(n, frozenset({n})))
    changed = sorted(n for n in graph.nodes if states[n] != UP)
    return {
        "scenario": scenario.to_dict(),
        "states": {n: states[n] for n in sorted(states)},
        "affected": [
            {"node": n, "name": graph.nodes[n].name, "state": states[n], "reason": reasons[n],
             "root_causes": [{"node": c, "name": graph.nodes[c].name} for c in causes.get(n, [])]}
            for n in changed
        ],
        "capacity": capacity,
        "counts": {s: sum(1 for v in states.values() if v == s) for s in (UP, DOWN, UNKNOWN)},
        "direct": sorted(direct),
        "note": "Design-path survival only. This is not a measured availability figure, SLA, RTO or RPO.",
    }


def run_all(graph: Graph, catalog: Catalog, extra: list[Scenario] | None = None) -> dict:
    scenarios = list(graph.scenarios) + list(extra or [])
    baseline = Scenario("baseline", "Baseline (nothing removed)", (), ())
    return {
        "kind": "scenarios",
        "semantic_hash": graph.semantic_hash(),
        "baseline": evaluate(graph, catalog, baseline),
        "results": [evaluate(graph, catalog, s) for s in sorted(scenarios, key=lambda s: (s.name, s.id))],
    }


def sweep(graph: Graph, catalog: Catalog) -> dict:
    """Try every single failure the model can express: each zone, each region and each component
    that something depends on. Report which dependents go DOWN or UNKNOWN in each case.

    This is the "single point of failure" view: a row whose loss takes a dependent DOWN is a
    single point of failure for that dependent, under the modelled dependencies only.
    """
    order, cyclic = dependency_order(graph)
    if cyclic:
        raise InvalidInput("dependency cycle; fix DEP-001 before running scenarios", code="dependency_cycle")
    dependents = sorted({r.node for r in graph.requirements})
    depended = sorted({m for r in graph.requirements for m in r.members})
    zones = sorted({z for n in graph.nodes for k, z in [failure_domain(graph, catalog, n)] if k == "zonal" and z})
    regions = sorted({r for n in graph.nodes if (r := region_of(graph, catalog, n)) is not None and r in all_regions(catalog)})
    cases: list[tuple[str, str, Scenario]] = []
    for z in zones:
        cases.append(("zone", z, Scenario(f"sweep-zone-{z}", f"Lose zone {z}", (z,), ())))
    for r in regions:
        cases.append(("region", r, Scenario(f"sweep-region-{r}", f"Lose region {r}", (r,), ())))
    for n in sorted(depended, key=lambda x: (graph.nodes[x].name, x)):
        cases.append(("component", n, Scenario(f"sweep-node-{n}", f"Lose {graph.nodes[n].name}", (), (n,))))
    rows = []
    spof = []
    for kind, target, scen in cases:
        res = evaluate(graph, catalog, scen)
        by_name = sorted(dependents, key=lambda n: (graph.nodes[n].name, n))
        down = [n for n in by_name if res["states"][n] == DOWN and n != target]
        unknown = [n for n in by_name if res["states"][n] == UNKNOWN and n != target]
        rows.append({
            "kind": kind, "target": target,
            "label": scen.name,
            "down": [{"node": n, "name": graph.nodes[n].name} for n in down],
            "unknown": [{"node": n, "name": graph.nodes[n].name} for n in unknown],
            "insufficient_capacity": [c["node"] for c in res["capacity"] if c["status"] == "INSUFFICIENT"],
            # Dependents lost only because something they need went down (not because they sit in the lost domain).
            "dependents_lost": [graph.nodes[n].name for n in down if n not in res["direct"]],
        })
        if kind == "component" and down:
            spof.append({"node": target, "name": graph.nodes[target].name,
                         "takes_down": [graph.nodes[n].name for n in down]})
    return {
        "kind": "sweep",
        "semantic_hash": graph.semantic_hash(),
        "dependents": [{"node": n, "name": graph.nodes[n].name} for n in dependents],
        "cases": rows,
        "single_points_of_failure": spof,
        "domain_risks": [{"kind": r["kind"], "target": r["target"], "takes_down": r["dependents_lost"]}
                         for r in rows if r["kind"] != "component" and r["dependents_lost"]],
        "note": "Single failures of modelled zones, regions and components only. Survival of design paths, not uptime.",
    }
