"""Deterministic validation engine.

Each rule is a pure function over an immutable graph and the pinned catalog. A rule reports PASS,
FAIL, UNKNOWN or NOT_APPLICABLE; UNKNOWN is never treated as safe. Structural rules run first, and
rules that depend on them skip subjects whose prerequisites failed, reporting UNKNOWN for those
subjects instead of a pass. A rule that crashes produces ERROR plus an UNKNOWN blocker, never a
silent success.
"""

from __future__ import annotations

import heapq
import re
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from .canonical import digest
from .catalog import Catalog, KindSpec
from .graph import Graph, normalise_number
from .netmath import Prefix, contains, find_overlaps, int_to_ip, parse_prefix, private_range_of

ENGINE_VERSION = "1.0.0"
MAX_FINDINGS = 10_000
SECRET_NAME = re.compile(r"(password|passwd|secret|token|private_key|access_key|api_key|connection_string)", re.I)
MANAGEMENT_PORTS = {22: "SSH", 3389: "RDP"}
PROTOCOLS = {"tcp", "udp", "icmp", "all"}


@dataclass
class Finding:
    rule: str
    status: str  # FAIL or UNKNOWN
    severity: str  # blocker, warning or info
    message: str
    nodes: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    remediation: str = ""
    blocks_export: bool = False
    suppressed: dict | None = None

    def to_dict(self) -> dict:
        out = {
            "rule": self.rule,
            "status": self.status,
            "severity": self.severity,
            "message": self.message,
            "nodes": self.nodes,
            "evidence": self.evidence,
            "remediation": self.remediation,
            "blocks_export": self.blocks_export,
        }
        if self.suppressed is not None:
            out["suppressed"] = self.suppressed
        return out


@dataclass
class RuleOutput:
    subjects: int = 0
    findings: list[Finding] = field(default_factory=list)


@dataclass
class Context:
    graph: Graph
    catalog: Catalog
    # Filled by earlier rules so later rules can skip broken prerequisites.
    prefixes: dict[str, Prefix] = field(default_factory=dict)
    bad_address: set[str] = field(default_factory=set)
    unknown_kind: set[str] = field(default_factory=set)

    def spec(self, node_id: str) -> KindSpec | None:
        return self.catalog.kind(self.graph.nodes[node_id].kind)

    def name(self, node_id: str) -> str:
        return self.graph.nodes[node_id].name


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    fn: Callable[[Context], RuleOutput]


# ---- helpers ------------------------------------------------------------------


def _check_value(ptype: str, value) -> str | None:
    if ptype in ("region", "zone", "domain", "string"):
        return None if isinstance(value, str) and value.strip() else "must be a non-empty string"
    if ptype == "cidr":
        return None if isinstance(value, str) else "must be a CIDR string"
    if ptype == "number":
        n = normalise_number(value)
        return None if n is not None and n >= 0 else "must be a non-negative number"
    if ptype == "ingress_rules":
        return None if isinstance(value, list) else "must be a list of ingress rules"
    return f"unsupported type {ptype}"


def _port_range(rule: dict) -> tuple[int, int] | None:
    port = rule.get("port")
    if port is None or port == "*":
        return (0, 65535)
    if isinstance(port, int) and not isinstance(port, bool):
        return (port, port)
    if isinstance(port, str) and re.fullmatch(r"\d{1,5}-\d{1,5}", port):
        lo, hi = (int(x) for x in port.split("-"))
        return (lo, hi)
    return None


def parse_ingress_rule(rule) -> tuple[dict | None, str | None]:
    """Validate one ingress rule. Returns (normalised rule, error)."""
    if not isinstance(rule, dict):
        return None, "rule must be an object"
    unknown = set(rule) - {"source", "protocol", "port", "description"}
    if unknown:
        return None, f"unknown rule fields {sorted(unknown)}"
    proto = rule.get("protocol")
    if proto not in PROTOCOLS:
        return None, f"protocol must be one of {sorted(PROTOCOLS)}"
    src = parse_prefix(rule.get("source"))
    if src.prefix is None:
        return None, f"source {rule.get('source')!r}: {src.error}"
    if proto in ("icmp", "all"):
        if rule.get("port") not in (None, "*"):
            return None, f"{proto} rules cannot name a port"
        ports = (0, 65535)
    else:
        ports = _port_range(rule)
        if ports is None or not (0 <= ports[0] <= ports[1] <= 65535):
            return None, "port must be 1-65535, a range like 8000-8080, or *"
    desc = rule.get("description", "")
    if not isinstance(desc, str) or len(desc) > 120:
        return None, "description must be a string of at most 120 characters"
    return {"source": src.prefix, "protocol": proto, "ports": ports, "description": desc}, None


def _ports_text(ports: tuple[int, int]) -> str:
    if ports == (0, 65535):
        return "all ports"
    return str(ports[0]) if ports[0] == ports[1] else f"{ports[0]}-{ports[1]}"


# ---- rules -------------------------------------------------------------------


def rule_known_kinds(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, node in sorted(ctx.graph.nodes.items()):
        out.subjects += 1
        if ctx.catalog.kind(node.kind) is None:
            ctx.unknown_kind.add(nid)
            out.findings.append(Finding(
                "CAT-001", "UNKNOWN", "blocker",
                f"{node.name}: kind {node.kind} is not in the pinned catalog, so nothing about it can be checked or exported",
                [nid], {"kind": node.kind, "catalog_digest": ctx.catalog.digest},
                "Replace it with a catalog kind or a generic concept component.", True,
            ))
    return out


def rule_properties(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, node in sorted(ctx.graph.nodes.items()):
        spec = ctx.spec(nid)
        if spec is None:
            continue
        out.subjects += 1
        for pname, pspec in sorted(spec.properties.items()):
            value = node.properties.get(pname)
            if value is None:
                if pspec.required:
                    if pspec.type == "cidr":
                        ctx.bad_address.add(nid)
                    out.findings.append(Finding(
                        "PROP-001", "FAIL", "blocker", f"{node.name}: required property '{pname}' is missing",
                        [nid], {"property": pname, "type": pspec.type}, f"Set '{pname}' in the inspector.", True,
                    ))
                continue
            problem = _check_value(pspec.type, value)
            if problem:
                if pspec.type == "cidr":
                    ctx.bad_address.add(nid)
                out.findings.append(Finding(
                    "PROP-001", "FAIL", "blocker", f"{node.name}: '{pname}' {problem}",
                    [nid], {"property": pname, "type": pspec.type}, f"Correct '{pname}'.", True,
                ))
    return out


def rule_undeclared_properties(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, node in sorted(ctx.graph.nodes.items()):
        spec = ctx.spec(nid)
        if spec is None:
            continue
        out.subjects += 1
        for pname in sorted(set(node.properties) - set(spec.properties)):
            if SECRET_NAME.search(pname):
                continue  # reported by SEC-005 with redaction
            out.findings.append(Finding(
                "PROP-002", "UNKNOWN", "warning",
                f"{node.name}: property '{pname}' is not defined for {spec.kind}; it is kept but not checked or exported",
                [nid], {"property": pname}, "Remove it or check the spelling.", False,
            ))
    return out


def rule_relations(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g = ctx.graph
    for nid in sorted(g.nodes):
        spec = ctx.spec(nid)
        if spec is None:
            continue
        if spec.parent_required:
            out.subjects += 1
            if nid not in g.parent:
                out.findings.append(Finding(
                    "REL-001", "FAIL", "blocker",
                    f"{ctx.name(nid)}: a {spec.label} must sit inside one of {', '.join(spec.parents)}",
                    [nid], {"allowed_parents": list(spec.parents)}, "Draw a 'contains' edge from its network.", True,
                ))
        if spec.owner_required:
            out.subjects += 1
            if nid not in g.owner:
                out.findings.append(Finding(
                    "REL-001", "FAIL", "blocker",
                    f"{ctx.name(nid)}: a {spec.label} needs an owning resource group",
                    [nid], {}, "Draw an 'owns' edge from a resource group.", True,
                ))
    for e in sorted(g.edges, key=lambda e: e.id):
        if e.source in ctx.unknown_kind or e.target in ctx.unknown_kind:
            out.subjects += 1
            out.findings.append(Finding(
                "REL-001", "UNKNOWN", "warning",
                f"{e.kind} edge {ctx.name(e.source)} -> {ctx.name(e.target)} touches an unknown kind and was not checked",
                [e.source, e.target], {"edge": e.id}, "", False,
            ))
    return out


def rule_address_syntax(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, node in sorted(ctx.graph.nodes.items()):
        spec = ctx.spec(nid)
        if spec is None or "cidr" not in spec.properties:
            continue
        value = node.properties.get("cidr")
        if value is None or not isinstance(value, str):
            ctx.bad_address.add(nid)
            continue
        out.subjects += 1
        res = parse_prefix(value)
        if res.prefix is None:
            ctx.bad_address.add(nid)
            fix = f" Did you mean {res.suggestion}?" if res.suggestion else ""
            out.findings.append(Finding(
                "NET-001", "FAIL", "blocker", f"{node.name}: CIDR {value!r} is invalid: {res.error}.{fix}",
                [nid], {"value": value, "suggestion": res.suggestion}, f"Use {res.suggestion}." if res.suggestion else "Enter an IPv4 CIDR.", True,
            ))
        else:
            ctx.prefixes[nid] = res.prefix
    return out


def _skip(rule: str, nid: str, ctx: Context, why: str) -> Finding:
    return Finding(rule, "UNKNOWN", "warning", f"{ctx.name(nid)}: not checked because {why}", [nid], {"prerequisite": why}, "", False)


def rule_subnet_containment(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g = ctx.graph
    for nid in sorted(g.nodes):
        spec = ctx.spec(nid)
        if spec is None or spec.address != "range":
            continue
        par = g.parent.get(nid)
        if par is None:
            continue
        pspec = ctx.spec(par)
        if pspec is None or pspec.address != "space":
            continue  # e.g. GCP networks have no address space of their own
        out.subjects += 1
        if nid in ctx.bad_address or par in ctx.bad_address:
            out.findings.append(_skip("NET-002", nid, ctx, "its own or its network's CIDR is invalid (see NET-001)"))
            continue
        inner, outer = ctx.prefixes[nid], ctx.prefixes[par]
        if not contains(outer, inner):
            out.findings.append(Finding(
                "NET-002", "FAIL", "blocker",
                f"{ctx.name(nid)}: {inner.text} is not inside {ctx.name(par)} ({outer.text})",
                [nid, par], {"subnet": inner.text, "network": outer.text},
                f"Pick a range inside {outer.text}.", True,
            ))
    return out


def rule_overlaps(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g = ctx.graph
    by_network: dict[str, list[str]] = defaultdict(list)
    for nid in sorted(g.nodes):
        spec = ctx.spec(nid)
        if spec is not None and spec.address == "range" and nid in g.parent:
            by_network[g.parent[nid]].append(nid)
    for net_id in sorted(by_network):
        members = by_network[net_id]
        out.subjects += 1
        usable = []
        for nid in members:
            if nid in ctx.bad_address:
                out.findings.append(_skip("NET-003", nid, ctx, "its CIDR is invalid (see NET-001)"))
            else:
                usable.append((nid, ctx.prefixes[nid]))
        overlaps, truncated = find_overlaps(usable)
        for ov in overlaps:
            out.findings.append(Finding(
                "NET-003", "FAIL", "blocker",
                f"{ctx.name(ov.a)} ({ctx.prefixes[ov.a].text}) overlaps {ctx.name(ov.b)} ({ctx.prefixes[ov.b].text}) in {ctx.name(net_id)}; shared addresses {ov.witness}",
                [ov.a, ov.b], {"network": net_id, "overlap_start": int_to_ip(ov.start), "overlap_end": int_to_ip(ov.end), "addresses": ov.end - ov.start + 1},
                "Give each subnet its own non-overlapping range.", True,
            ))
        if truncated:
            out.findings.append(Finding("NET-003", "UNKNOWN", "warning", "overlap output truncated", [net_id], {}, "", False))
    return out


def rule_linked_networks(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for e in sorted(ctx.graph.edges_of("links"), key=lambda e: e.id):
        out.subjects += 1
        a, b = e.source, e.target
        if a not in ctx.prefixes or b not in ctx.prefixes:
            out.findings.append(_skip("NET-004", a, ctx, "a linked network has no valid address space"))
            continue
        ov, _ = find_overlaps([(a, ctx.prefixes[a]), (b, ctx.prefixes[b])])
        if ov:
            out.findings.append(Finding(
                "NET-004", "FAIL", "warning",
                f"Linked networks {ctx.name(a)} and {ctx.name(b)} reuse addresses {ov[0].witness}",
                [a, b], {"edge": e.id}, "Linked networks need distinct address spaces. Unlinked networks may reuse ranges.", False,
            ))
    return out


def _region_of(ctx: Context, nid: str) -> str | None:
    value = ctx.graph.inherited(nid, "region")
    return value if isinstance(value, str) else None


def rule_placement(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g, cat = ctx.graph, ctx.catalog
    for nid in sorted(g.nodes):
        spec = ctx.spec(nid)
        if spec is None or spec.provider == "generic":
            continue
        node = g.nodes[nid]
        prov = spec.provider
        if "region" in spec.properties and isinstance(node.properties.get("region"), str):
            out.subjects += 1
            region = node.properties["region"]
            if not cat.region_known(prov, region):
                out.findings.append(Finding(
                    "PLACE-001", "UNKNOWN", "warning",
                    f"{node.name}: region {region!r} is not in the pinned {prov} catalog, so placement cannot be checked",
                    [nid], {"region": region}, "Use a catalog region or update the catalog in a reviewed release.", True,
                ))
        zone = node.properties.get("zone")
        if spec.scope == "zonal" and isinstance(zone, str):
            out.subjects += 1
            zone_region = cat.zone_region(prov, zone) if prov != "azure" else None
            region = _region_of(ctx, nid)
            if prov == "azure":
                if region is None or not cat.region_known(prov, region):
                    out.findings.append(_skip("PLACE-001", nid, ctx, "its region is unknown"))
                elif zone not in cat.regions[prov][region]:
                    out.findings.append(Finding(
                        "PLACE-001", "FAIL", "blocker", f"{node.name}: zone {zone!r} is not offered in {region} in the pinned catalog",
                        [nid], {"zone": zone, "region": region}, f"Use one of {', '.join(cat.regions[prov][region])}.", True,
                    ))
                continue
            if zone_region is None:
                out.findings.append(Finding(
                    "PLACE-001", "UNKNOWN", "warning", f"{node.name}: zone {zone!r} is not in the pinned {prov} catalog",
                    [nid], {"zone": zone}, "Use a catalog zone.", True,
                ))
            elif region is None:
                out.findings.append(_skip("PLACE-001", nid, ctx, "no region is set on it or its network"))
            elif zone_region != region:
                out.findings.append(Finding(
                    "PLACE-001", "FAIL", "blocker",
                    f"{node.name}: zone {zone} is in {zone_region}, but its network is in {region}",
                    [nid, *g.ancestors(nid)[:1]], {"zone": zone, "zone_region": zone_region, "network_region": region},
                    f"Pick a zone in {region}.", True,
                ))
    # Azure NSG must be in the same region as the subnets it is attached to.
    for e in sorted(g.edges_of("attaches"), key=lambda e: e.id):
        s, t = ctx.spec(e.source), ctx.spec(e.target)
        if s is None or t is None or s.provider != "azure":
            continue
        out.subjects += 1
        r1, r2 = _region_of(ctx, e.source), _region_of(ctx, e.target)
        if r1 and r2 and r1 != r2:
            out.findings.append(Finding(
                "PLACE-001", "FAIL", "blocker",
                f"{ctx.name(e.source)} is in {r1} but is attached to {ctx.name(e.target)} in {r2}",
                [e.source, e.target], {"edge": e.id}, "Attach a security group from the same region.", True,
            ))
    return out


def rule_zone_spread(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g = ctx.graph
    for nid in sorted(g.nodes):
        node = g.nodes[nid]
        if node.kind != "aws.vpc" or node.properties.get("min_zones") is None:
            continue
        need = normalise_number(node.properties["min_zones"])
        if need is None:
            continue
        out.subjects += 1
        zones = sorted({str(g.nodes[c].properties.get("zone")) for c in g.children.get(nid, [])
                        if g.nodes[c].kind == "aws.subnet" and g.nodes[c].properties.get("zone")})
        if len(zones) < need:
            out.findings.append(Finding(
                "PLACE-002", "FAIL", "blocker",
                f"{node.name}: needs subnets in at least {need} zones but has {len(zones)} ({', '.join(zones) or 'none'})",
                [nid], {"required": int(need), "zones": zones}, "Move a subnet to another zone.", True,
            ))
    return out


def _policy_rules(ctx: Context) -> list[tuple[str, int, dict | None, str | None]]:
    out = []
    for nid in sorted(ctx.graph.nodes):
        spec = ctx.spec(nid)
        if spec is None or spec.role != "policy":
            continue
        rules = ctx.graph.nodes[nid].properties.get("ingress") or []
        if not isinstance(rules, list):
            continue
        for i, r in enumerate(rules):
            parsed, err = parse_ingress_rule(r)
            out.append((nid, i, parsed, err))
    return out


def rule_policy_syntax(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, i, _parsed, err in _policy_rules(ctx):
        out.subjects += 1
        if err:
            out.findings.append(Finding(
                "SEC-001", "FAIL", "blocker", f"{ctx.name(nid)}: ingress rule {i + 1} is invalid: {err}",
                [nid], {"rule_index": i}, "Fix or remove the rule.", True,
            ))
    return out


def rule_public_management(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, i, parsed, _ in _policy_rules(ctx):
        if parsed is None:
            continue
        out.subjects += 1
        if parsed["source"].length != 0 or parsed["protocol"] not in ("tcp", "all"):
            continue
        lo, hi = parsed["ports"]
        hit = [f"{name} ({port})" for port, name in MANAGEMENT_PORTS.items() if lo <= port <= hi]
        if hit:
            out.findings.append(Finding(
                "SEC-002", "FAIL", "blocker",
                f"{ctx.name(nid)}: ingress rule {i + 1} opens {', '.join(hit)} to the whole internet ({parsed['source'].text})",
                [nid], {"rule_index": i, "ports": _ports_text(parsed["ports"])},
                "Limit management access to a private range or a bastion network.", True,
            ))
    return out


def rule_unrestricted_ingress(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, i, parsed, _ in _policy_rules(ctx):
        if parsed is None:
            continue
        out.subjects += 1
        if parsed["source"].length != 0:
            continue
        lo, hi = parsed["ports"]
        if parsed["protocol"] in ("tcp", "all") and any(lo <= p <= hi for p in MANAGEMENT_PORTS):
            continue  # already reported by SEC-002
        out.findings.append(Finding(
            "SEC-003", "FAIL", "blocker",
            f"{ctx.name(nid)}: ingress rule {i + 1} allows {parsed['protocol']} {_ports_text(parsed['ports'])} from anywhere; Architekt exports private network modules only",
            [nid], {"rule_index": i}, "Use a private source range. Public entry points stay in the design report.", True,
        ))
    return out


def rule_missing_policy(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g = ctx.graph
    attachable = {k for spec in ctx.catalog.kinds.values() for k in spec.attaches_to}
    for nid in sorted(g.nodes):
        spec = ctx.spec(nid)
        if spec is None or spec.kind not in attachable:
            continue
        out.subjects += 1
        if not g.attached_policies(nid):
            out.findings.append(Finding(
                "SEC-004", "UNKNOWN", "warning",
                f"{ctx.name(nid)}: no security policy is attached, so its access cannot be assessed (this is not the same as safe)",
                [nid], {}, "Attach a security group, NSG or firewall rule set.", False,
            ))
    return out


def rule_secret_fields(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, node in sorted(ctx.graph.nodes.items()):
        out.subjects += 1
        for pname in sorted(node.properties):
            if SECRET_NAME.search(pname):
                out.findings.append(Finding(
                    "SEC-005", "FAIL", "blocker",
                    f"{node.name}: property '{pname}' looks like a secret. Architekt never stores or exports credentials",
                    [nid], {"property": pname, "value": "[redacted]"},
                    "Remove it and supply secrets through your deployment tooling.", True,
                ))
    return out


NAME_PATTERNS = {
    "azure": (re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,62}[A-Za-z0-9_])?$"),
              "1-64 letters, digits, '.', '_' or '-', starting with a letter or digit and not ending in '.' or '-'"),
    "gcp": (re.compile(r"^[a-z]([-a-z0-9]{0,58}[a-z0-9])?$"),
            "lowercase letters, digits and '-', starting with a letter, at most 60 characters"),
    "aws.security_group": (re.compile(r"^(?!sg-)[A-Za-z0-9 ._\-:/()#,@\[\]+=&;{}!$*]{1,255}$"),
                           "ASCII letters, digits and common punctuation, not starting with 'sg-'"),
}


def rule_resource_names(ctx: Context) -> RuleOutput:
    """Names become real resource names for Azure, GCP and AWS security groups."""
    out = RuleOutput()
    for nid, node in sorted(ctx.graph.nodes.items()):
        spec = ctx.spec(nid)
        if spec is None or not spec.exportable:
            continue
        key = spec.kind if spec.kind in NAME_PATTERNS else spec.provider
        if key not in NAME_PATTERNS:
            continue
        out.subjects += 1
        pattern, rule_text = NAME_PATTERNS[key]
        if not pattern.match(node.name):
            out.findings.append(Finding(
                "NAME-001", "FAIL", "blocker", f"{node.name!r} is not a valid {spec.label} name: use {rule_text}",
                [nid], {"name": node.name}, "Rename it in the inspector.", True,
            ))
    return out


def dependency_order(graph: Graph) -> tuple[list[str], list[str]]:
    """Kahn topological order over requirement edges (member before dependent).

    Ties break by node id so the order is stable. Returns (order, nodes left in a cycle).
    """
    deps: dict[str, set[str]] = defaultdict(set)
    for r in graph.requirements:
        deps[r.node].update(r.members)
    indeg = {n: len(deps.get(n, ())) for n in graph.nodes}
    users: dict[str, list[str]] = defaultdict(list)
    for n, ms in deps.items():
        for m in ms:
            users[m].append(n)
    heap = sorted(n for n, d in indeg.items() if d == 0)
    heapq.heapify(heap)
    order: list[str] = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users.get(n, []):
            indeg[u] -= 1
            if indeg[u] == 0:
                heapq.heappush(heap, u)
    done = set(order)
    left = sorted(n for n in graph.nodes if n not in done)
    return order, left


def _cycle_witness(graph: Graph, left: list[str]) -> list[str]:
    deps: dict[str, set[str]] = defaultdict(set)
    for r in graph.requirements:
        deps[r.node].update(m for m in r.members if m in left)
    start = left[0]
    path, seen = [start], {start: 0}
    cur = start
    while True:
        nxt = sorted(deps[cur])[0]
        if nxt in seen:
            return path[seen[nxt]:] + [nxt]
        seen[nxt] = len(path)
        path.append(nxt)
        cur = nxt


def rule_dependency_cycles(ctx: Context) -> RuleOutput:
    out = RuleOutput(subjects=len(ctx.graph.requirements))
    if not ctx.graph.requirements:
        return out
    _, left = dependency_order(ctx.graph)
    if left:
        cyc = _cycle_witness(ctx.graph, left)
        out.findings.append(Finding(
            "DEP-001", "FAIL", "blocker",
            "Dependency cycle: " + " -> ".join(ctx.name(n) for n in cyc),
            sorted(set(cyc)), {"cycle": cyc}, "Break the cycle; scenarios cannot be evaluated until then.", False,
        ))
    return out


def failure_domain(graph: Graph, catalog: Catalog, nid: str) -> tuple[str, str | None]:
    """Return (placement kind, domain). Kind is 'scoped' for regional/global resources (not lost with
    a single zone), 'zonal' with the zone, or 'unplaced' when a zonal thing has no known zone."""
    spec = catalog.kind(graph.nodes[nid].kind)
    if spec is not None and spec.scope in ("regional", "global"):
        return "scoped", None
    zone = graph.inherited(nid, "zone")
    if isinstance(zone, str) and zone:
        return "zonal", zone
    return "unplaced", None


def rule_unplaced_dependencies(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    g = ctx.graph
    involved = sorted({r.node for r in g.requirements} | {m for r in g.requirements for m in r.members})
    for nid in involved:
        out.subjects += 1
        if ctx.spec(nid) is None:
            continue
        kind, _ = failure_domain(g, ctx.catalog, nid)
        if kind == "unplaced":
            out.findings.append(Finding(
                "DEP-002", "UNKNOWN", "warning",
                f"{ctx.name(nid)}: no zone is modelled, so zone-loss scenarios report it as UNKNOWN",
                [nid], {}, "Set a zone (failure domain) on it or its subnet.", False,
            ))
    return out


# ---- address sizing and private ranges (C09) ----------------------------------------


def rule_prefix_limits(ctx: Context) -> RuleOutput:
    """Provider limits on network and subnet sizes come from the pinned catalog, not from code."""
    out = RuleOutput()
    for nid in sorted(ctx.prefixes):
        spec = ctx.spec(nid)
        if spec is None or spec.prefix_limits is None:
            continue
        out.subjects += 1
        pref = ctx.prefixes[nid]
        shortest, longest = spec.prefix_limits
        usable = pref.size - spec.reserved_addresses
        evidence = {"prefix_length": pref.length, "allowed": f"/{shortest} to /{longest}", "addresses": pref.size,
                    "reserved_by_provider": spec.reserved_addresses, "usable": max(usable, 0)}
        if not shortest <= pref.length <= longest:
            out.findings.append(Finding(
                "NET-005", "FAIL", "blocker",
                f"{ctx.name(nid)}: /{pref.length} is outside the {spec.label} size limits (/{shortest} to /{longest})",
                [nid], evidence, f"Use a prefix length between /{shortest} and /{longest}.", True,
            ))
    return out


def rule_private_ranges(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid in sorted(ctx.prefixes):
        spec = ctx.spec(nid)
        if spec is None or spec.address not in ("space", "range"):
            continue
        out.subjects += 1
        pref = ctx.prefixes[nid]
        if private_range_of(pref) is None:
            out.findings.append(Finding(
                "NET-006", "FAIL", "warning",
                f"{ctx.name(nid)}: {pref.text} is not inside a private range (10/8, 172.16/12, 192.168/16 or 100.64/10)",
                [nid], {"cidr": pref.text},
                "Use private address space unless you own this public range and mean to use it.", False,
            ))
    return out


# ---- route table associations (C06, C09) ---------------------------------------------


def rule_route_associations(ctx: Context) -> RuleOutput:
    """A subnet takes exactly one explicit route table, from its own network."""
    out = RuleOutput()
    g = ctx.graph
    by_subnet: dict[str, list[str]] = defaultdict(list)
    for e in sorted(g.edges_of("associates"), key=lambda e: e.id):
        s, t = ctx.spec(e.source), ctx.spec(e.target)
        if s is None or t is None or s.role != "route_table":
            continue
        by_subnet[e.target].append(e.source)
        out.subjects += 1
        net_rt, net_sn = g.parent.get(e.source), g.parent.get(e.target)
        if net_rt and net_sn and net_rt != net_sn:
            out.findings.append(Finding(
                "ROUTE-001", "FAIL", "blocker",
                f"{ctx.name(e.source)} belongs to {ctx.name(net_rt)} but is associated with {ctx.name(e.target)} in {ctx.name(net_sn)}",
                [e.source, e.target], {"edge": e.id}, "Associate a route table from the subnet's own network.", True,
            ))
    for sn in sorted(by_subnet):
        if len(by_subnet[sn]) > 1:
            out.findings.append(Finding(
                "ROUTE-001", "FAIL", "blocker",
                f"{ctx.name(sn)} is associated with {len(by_subnet[sn])} route tables "
                f"({', '.join(ctx.name(r) for r in by_subnet[sn])}); a subnet uses exactly one",
                [sn, *by_subnet[sn]], {"route_tables": by_subnet[sn]}, "Keep one association.", True,
            ))
    return out


def rule_route_declared(ctx: Context) -> RuleOutput:
    """Subnets in a network that models route tables should say which one they use."""
    out = RuleOutput()
    g = ctx.graph
    associated = {e.target for e in g.edges_of("associates")}
    for nid in sorted(g.nodes):
        spec = ctx.spec(nid)
        if spec is None or spec.role != "subnet":
            continue
        rt_kinds = {k for k, sp in ctx.catalog.kinds.items() if sp.role == "route_table" and spec.kind in sp.associates_with}
        if not rt_kinds:
            continue
        out.subjects += 1
        if nid not in associated:
            out.findings.append(Finding(
                "ROUTE-002", "UNKNOWN", "warning",
                f"{ctx.name(nid)}: no route table is associated, so it would use the network's main route table, "
                "which Architekt does not model",
                [nid], {}, "Associate an explicit route table.", False,
            ))
    return out


# ---- security boundaries (C10) -------------------------------------------------------


def _network_of(g: Graph, nid: str, catalog: Catalog) -> str | None:
    for cand in g.ancestors(nid):
        spec = catalog.kind(g.nodes[cand].kind)
        if spec is not None and spec.role == "network":
            return cand
    return None


def rule_policy_scope(ctx: Context) -> RuleOutput:
    """A policy only protects resources in its own network."""
    out = RuleOutput()
    g = ctx.graph
    for e in sorted(g.edges_of("attaches"), key=lambda e: e.id):
        s = ctx.spec(e.source)
        if s is None or s.role != "policy":
            continue
        out.subjects += 1
        own = e.source if s.role == "network" else _network_of(g, e.source, ctx.catalog)
        target = _network_of(g, e.target, ctx.catalog)
        if own is None or target is None:
            if s.provider != "azure":  # Azure NSGs are owned by resource groups, checked by PLACE-001
                out.findings.append(_skip("SEC-006", e.source, ctx, "the policy or its target is not inside a network"))
            continue
        if own != target:
            out.findings.append(Finding(
                "SEC-006", "FAIL", "blocker",
                f"{ctx.name(e.source)} belongs to {ctx.name(own)} but is attached to {ctx.name(e.target)} in {ctx.name(target)}",
                [e.source, e.target], {"edge": e.id, "policy_network": own, "target_network": target},
                "Attach a policy defined in the target's own network.", True,
            ))
    return out


def rule_external_boundary(ctx: Context) -> RuleOutput:
    """Traffic from the internet must enter through a declared, reviewed entry point."""
    out = RuleOutput()
    g = ctx.graph
    for e in sorted(g.edges_of("traffic"), key=lambda e: e.id):
        s, t = ctx.spec(e.source), ctx.spec(e.target)
        if s is None or s.role != "external":
            continue
        out.subjects += 1
        port = e.properties.get("port")
        proto = e.properties.get("protocol")
        reviewed = e.properties.get("reviewed") is True
        if t is not None and t.kind == "generic.load_balancer":
            if port is None or proto is None:
                out.findings.append(Finding(
                    "SEC-007", "UNKNOWN", "warning",
                    f"Internet traffic to {ctx.name(e.target)} does not declare protocol and port, so the boundary cannot be reviewed",
                    [e.source, e.target], {"edge": e.id}, "Set protocol and port on the traffic edge.", False,
                ))
            continue
        if not reviewed:
            out.findings.append(Finding(
                "SEC-007", "FAIL", "warning",
                f"Internet traffic goes straight to {ctx.name(e.target)} without a load balancer or a recorded review",
                [e.source, e.target], {"edge": e.id, "protocol": proto, "port": port},
                "Route it through a load balancer, or mark the edge reviewed with a review note.", False,
            ))
    return out


def rule_wide_ports(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, i, parsed, _ in _policy_rules(ctx):
        if parsed is None or parsed["source"].length == 0:
            continue  # unparsable rules are SEC-001, internet sources are SEC-002/003
        out.subjects += 1
        lo, hi = parsed["ports"]
        span = hi - lo + 1
        if parsed["protocol"] == "all" or (parsed["protocol"] in ("tcp", "udp") and span > 1024):
            out.findings.append(Finding(
                "SEC-008", "FAIL", "warning",
                f"{ctx.name(nid)}: ingress rule {i + 1} allows {parsed['protocol']} {_ports_text(parsed['ports'])} "
                f"from {parsed['source'].text}; that is wider than most services need",
                [nid], {"rule_index": i, "ports": span if parsed["protocol"] != "all" else "all protocols"},
                "Allow only the ports the service listens on.", False,
            ))
    return out


def rule_rule_descriptions(ctx: Context) -> RuleOutput:
    out = RuleOutput()
    for nid, i, parsed, _ in _policy_rules(ctx):
        if parsed is None:
            continue
        out.subjects += 1
        if not (parsed.get("description") or "").strip():
            out.findings.append(Finding(
                "SEC-009", "FAIL", "info",
                f"{ctx.name(nid)}: ingress rule {i + 1} has no description, so reviewers cannot tell why it exists",
                [nid], {"rule_index": i}, "Add a short description of who needs this access.", False,
            ))
    return out


# ---- resilience checks derived from the dependency model (C11) -----------------------


def zone_of(graph: Graph, catalog: Catalog, nid: str) -> str | None:
    kind, zone = failure_domain(graph, catalog, nid)
    return zone if kind == "zonal" else None


def rule_group_zone_loss(ctx: Context) -> RuleOutput:
    """A k-of-n group that declares redundancy should keep k members after any single zone loss."""
    out = RuleOutput()
    g = ctx.graph
    for r in sorted(g.requirements, key=lambda r: r.id):
        if r.k >= len(r.members):
            continue  # no redundancy declared, nothing to check
        out.subjects += 1
        zones: dict[str, list[str]] = defaultdict(list)
        unplaced = []
        for m in r.members:
            z = zone_of(g, ctx.catalog, m)
            if z is None and failure_domain(g, ctx.catalog, m)[0] == "unplaced":
                unplaced.append(m)
            elif z is not None:
                zones[z].append(m)
        if unplaced:
            out.findings.append(Finding(
                "RES-001", "UNKNOWN", "warning",
                f"{ctx.name(r.node)}: zone spread of its {r.k}-of-{len(r.members)} group cannot be checked; "
                f"{', '.join(ctx.name(m) for m in unplaced)} have no zone",
                [r.node, *unplaced], {"requirement": r.id}, "Set zones on every member.", False,
            ))
            continue
        for zone in sorted(zones):
            left = len(r.members) - len(zones[zone])
            if left < r.k:
                out.findings.append(Finding(
                    "RES-001", "FAIL", "warning",
                    f"{ctx.name(r.node)} needs {r.k} of {len(r.members)} but losing zone {zone} leaves {left} "
                    f"({', '.join(ctx.name(m) for m in zones[zone])} are all in {zone})",
                    [r.node, *zones[zone]], {"requirement": r.id, "zone": zone, "remaining": left},
                    "Spread the group's members over more zones.", False,
                ))
                break
    return out


def rule_shared_dependency(ctx: Context) -> RuleOutput:
    """Replicas declared as redundant but all needing the same single component fail together."""
    out = RuleOutput()
    g = ctx.graph
    needs: dict[str, set[str]] = defaultdict(set)
    for r in g.requirements:
        if r.k == len(r.members):
            needs[r.node].update(r.members)  # hard dependencies only
    for r in sorted(g.requirements, key=lambda r: r.id):
        if r.k >= len(r.members):
            continue
        out.subjects += 1
        common = set.intersection(*(needs.get(m, set()) for m in r.members)) if r.members else set()
        for shared in sorted(common):
            out.findings.append(Finding(
                "RES-002", "FAIL", "warning",
                f"{ctx.name(r.node)}: its redundant members ({', '.join(ctx.name(m) for m in r.members)}) all need "
                f"{ctx.name(shared)}, so losing {ctx.name(shared)} takes them all down together",
                [r.node, shared, *r.members], {"requirement": r.id, "shared": shared},
                f"Add a replica of {ctx.name(shared)} or a failover group, then model it as a k-of-n requirement.", False,
            ))
    return out


RULES: tuple[Rule, ...] = (
    Rule("CAT-001", "Resource kinds are in the pinned catalog", rule_known_kinds),
    Rule("PROP-001", "Required properties are present and typed", rule_properties),
    Rule("PROP-002", "No undeclared properties", rule_undeclared_properties),
    Rule("REL-001", "Required containment and ownership", rule_relations),
    Rule("NET-001", "CIDR syntax", rule_address_syntax),
    Rule("NET-002", "Subnets inside their network", rule_subnet_containment),
    Rule("NET-003", "No overlapping subnets in a network", rule_overlaps),
    Rule("NET-004", "Linked networks do not reuse addresses", rule_linked_networks),
    Rule("NET-005", "Network and subnet sizes within provider limits", rule_prefix_limits),
    Rule("NET-006", "Address space is private", rule_private_ranges),
    Rule("ROUTE-001", "One route table per subnet, from the same network", rule_route_associations),
    Rule("ROUTE-002", "Subnets declare their route table", rule_route_declared),
    Rule("PLACE-001", "Region and zone placement", rule_placement),
    Rule("PLACE-002", "Declared zone spread", rule_zone_spread),
    Rule("NAME-001", "Names fit provider naming rules", rule_resource_names),
    Rule("SEC-001", "Ingress rule syntax", rule_policy_syntax),
    Rule("SEC-002", "No management ports open to the internet", rule_public_management),
    Rule("SEC-003", "No unrestricted ingress in exported modules", rule_unrestricted_ingress),
    Rule("SEC-004", "Workloads have an attached policy", rule_missing_policy),
    Rule("SEC-005", "No secrets in the model", rule_secret_fields),
    Rule("SEC-006", "Policies attach inside their own network", rule_policy_scope),
    Rule("SEC-007", "Internet traffic enters through a reviewed boundary", rule_external_boundary),
    Rule("SEC-008", "Ingress port ranges are narrow", rule_wide_ports),
    Rule("SEC-009", "Ingress rules explain themselves", rule_rule_descriptions),
    Rule("DEP-001", "No dependency cycles", rule_dependency_cycles),
    Rule("DEP-002", "Dependencies have a failure domain", rule_unplaced_dependencies),
    Rule("RES-001", "Redundant groups survive one zone loss", rule_group_zone_loss),
    Rule("RES-002", "Redundant members do not share a single dependency", rule_shared_dependency),
)


def rules_digest(rules: tuple[Rule, ...] = RULES) -> str:
    return digest({"engine": ENGINE_VERSION, "rules": [[r.id, r.title] for r in rules]})


def export_eligibility(graph: Graph, catalog: Catalog, findings: list[Finding]) -> dict:
    reasons: list[str] = []
    providers = set()
    concept = []
    for nid in sorted(graph.nodes):
        spec = catalog.kind(graph.nodes[nid].kind)
        if spec is None:
            continue
        if spec.exportable:
            providers.add(spec.provider)
        else:
            concept.append(nid)
    if concept:
        reasons.append(f"{len(concept)} concept-only component(s) cannot be exported as code: "
                       + ", ".join(graph.nodes[n].name for n in concept[:5]) + ("..." if len(concept) > 5 else ""))
    if len(providers) > 1:
        reasons.append(f"mixed providers in one module ({', '.join(sorted(providers))}); export one provider per design")
    if not providers and not concept:
        reasons.append("nothing exportable in this design")
    blockers = [f for f in findings if f.blocks_export]
    if blockers:
        reasons.append(f"{len(blockers)} blocking diagnostic(s) must be fixed first")
    return {
        "eligible": not reasons,
        "provider": next(iter(providers)) if len(providers) == 1 else None,
        "reasons": reasons,
        "concept_only_nodes": concept,
    }


SUPPRESSION_RULE = ("SUP-001", "Suppressions are current and never hide blockers")


def apply_suppressions(graph: Graph, findings: list[Finding], as_of: str) -> tuple[list[Finding], int]:
    """Mark findings hidden by a current suppression. Returns (SUP-001 findings, subjects)."""
    meta: list[Finding] = []
    for sup in sorted(graph.suppressions, key=lambda s: s.id):
        targets = [f for f in findings if f.rule == sup.rule and (sup.node is None or sup.node in f.nodes)]
        nodes = [sup.node] if sup.node else []
        if not targets:
            meta.append(Finding("SUP-001", "FAIL", "info",
                                f"suppression for {sup.rule} matches no current finding; remove it",
                                nodes, {"suppression": sup.id}, "Delete the stale suppression.", False))
            continue
        if sup.expires < as_of:
            meta.append(Finding("SUP-001", "FAIL", "warning",
                                f"suppression for {sup.rule} expired on {sup.expires}; its findings are shown again",
                                nodes, {"suppression": sup.id, "reason": sup.reason}, "Fix the finding or renew the exception.", False))
            continue
        for f in targets:
            if f.blocks_export or f.severity == "blocker":
                meta.append(Finding("SUP-001", "FAIL", "warning",
                                    f"suppression for {sup.rule} cannot hide a blocker: {f.message}",
                                    f.nodes, {"suppression": sup.id}, "Blockers must be fixed, not suppressed.", False))
            else:
                f.suppressed = {"id": sup.id, "reason": sup.reason, "expires": sup.expires}
    return meta, len(graph.suppressions)


def validate(graph: Graph, catalog: Catalog, rules: tuple[Rule, ...] = RULES, as_of: str | None = None) -> dict:
    """Run every rule. ``as_of`` (ISO date) only matters for suppression expiry and defaults to today."""
    started = time.perf_counter()
    as_of = as_of or date.today().isoformat()
    ctx = Context(graph, catalog)
    rule_rows: list[dict] = []
    findings: list[Finding] = []
    truncated = False
    for rule in rules:
        try:
            result = rule.fn(ctx)
        except Exception as exc:  # a broken rule must never look like a pass
            result = RuleOutput(1, [Finding(rule.id, "UNKNOWN", "blocker",
                                            f"rule {rule.id} failed to run ({type(exc).__name__}); no conclusion was reached",
                                            [], {"error": type(exc).__name__}, "Report this as a bug.", True)])
            status = "ERROR"
        else:
            status = None
        mine = list(result.findings)
        rule_rows.append({"rule": rule.id, "title": rule.title, "status": status, "subjects": result.subjects,
                          "findings": len(mine), "_findings": mine})
        for f in mine:
            if len(findings) >= MAX_FINDINGS:
                truncated = True
                break
            findings.append(f)
    if graph.suppressions:
        meta, subjects = apply_suppressions(graph, findings, as_of)
        rule_rows.append({"rule": SUPPRESSION_RULE[0], "title": SUPPRESSION_RULE[1], "status": None,
                          "subjects": subjects, "findings": len(meta), "_findings": meta})
        findings.extend(meta)
    for row in rule_rows:
        mine = row.pop("_findings")
        live = [f for f in mine if f.suppressed is None]
        row["suppressed"] = len(mine) - len(live)
        if row["status"] is not None:
            continue  # ERROR stays ERROR
        if any(f.status == "FAIL" for f in live):
            row["status"] = "FAIL"
        elif any(f.status == "UNKNOWN" for f in live):
            row["status"] = "UNKNOWN"
        elif mine:
            row["status"] = "ACCEPTED"  # only suppressed findings left: an exception, never a pass
        elif row["subjects"]:
            row["status"] = "PASS"
        else:
            row["status"] = "NOT_APPLICABLE"
    findings.sort(key=lambda f: (f.rule, f.nodes, f.message))
    counts = defaultdict(int)
    for row in rule_rows:
        counts[row["status"]] += 1
    return {
        "kind": "validation",
        "engine_version": ENGINE_VERSION,
        "rules_digest": rules_digest(rules),
        "catalog_digest": catalog.digest,
        "semantic_hash": graph.semantic_hash(),
        "as_of": as_of if graph.suppressions else None,
        "summary": {
            "rules": dict(sorted(counts.items())),
            "blockers": sum(1 for f in findings if f.severity == "blocker" and f.suppressed is None),
            "warnings": sum(1 for f in findings if f.severity == "warning" and f.suppressed is None),
            "info": sum(1 for f in findings if f.severity == "info" and f.suppressed is None),
            "unknown": sum(1 for f in findings if f.status == "UNKNOWN" and f.suppressed is None),
            "suppressed": sum(1 for f in findings if f.suppressed is not None),
            "findings": len(findings),
            "truncated": truncated,
        },
        "rules": rule_rows,
        "findings": [f.to_dict() for f in findings],
        "export": export_eligibility(graph, catalog, findings),
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
    }


# ---- rule metadata (for /v1/rules, `architekt rules` and docs/rules.md) --------------------------

RULE_INFO: dict[str, tuple[str, str, str]] = {
    # id: (usual severity, blocks export, why it matters)
    "CAT-001": ("blocker", "yes", "A kind outside the pinned catalog has no known properties, relations or export mapping."),
    "PROP-001": ("blocker", "yes", "Missing or mistyped properties make every later check guess."),
    "PROP-002": ("blocker", "yes", "Undeclared properties would be silently dropped from exported code."),
    "REL-001": ("blocker", "yes", "Subnets, policies and route tables only make sense inside their network."),
    "NET-001": ("blocker", "yes", "An address that does not parse cannot be checked for overlap or containment."),
    "NET-002": ("blocker", "yes", "A subnet outside its network's address space cannot be created."),
    "NET-003": ("blocker", "yes", "Overlapping subnets in one network are rejected by every provider."),
    "NET-004": ("blocker", "yes", "Peered or linked networks with shared addresses cannot route to each other."),
    "NET-005": ("blocker", "yes", "Each provider has a smallest and largest network and subnet size."),
    "NET-006": ("warning", "no", "Public address space in a private network is usually a typo and collides with the internet."),
    "ROUTE-001": ("blocker", "yes", "A subnet can use one route table, and only one from its own network."),
    "ROUTE-002": ("warning", "no", "Without a declared route table the subnet falls back to a default nobody reviewed."),
    "PLACE-001": ("blocker", "yes", "Unknown regions or zones, or a zone outside its region, cannot be deployed."),
    "PLACE-002": ("warning", "no", "A redundancy requirement spread across one zone is not redundant."),
    "NAME-001": ("blocker", "yes", "Names that break provider rules fail at apply time."),
    "SEC-001": ("blocker", "yes", "An ingress rule that does not parse cannot be reviewed or exported."),
    "SEC-002": ("blocker", "yes", "SSH, RDP and database ports open to the internet are the most common breach path."),
    "SEC-003": ("blocker", "yes", "Unrestricted ingress in exported code ships the gap straight to production."),
    "SEC-004": ("warning", "no", "Workloads without an attached policy rely on provider defaults."),
    "SEC-005": ("blocker", "yes", "Secrets in a design end up in reports, exports and backups."),
    "SEC-006": ("blocker", "yes", "A policy attached across networks does not protect anything."),
    "SEC-007": ("warning", "no", "Internet traffic should enter through a declared, reviewed boundary such as a load balancer."),
    "SEC-008": ("warning", "no", "Wide port ranges usually open more than the service needs."),
    "SEC-009": ("info", "no", "A short description on each ingress rule makes reviews and audits quicker."),
    "DEP-001": ("blocker", "yes", "A dependency cycle has no safe start order and hides failure loops."),
    "DEP-002": ("warning", "no", "Without a zone or region, failure scenarios report UNKNOWN for the dependency."),
    "RES-001": ("warning", "no", "Redundancy that one zone outage can defeat gives a false sense of safety."),
    "RES-002": ("warning", "no", "Replicas that all need one shared component fail together when it does."),
}


def rules_metadata(rules: tuple[Rule, ...] = RULES) -> list[dict]:
    out = []
    for r in rules:
        sev, blocks, why = RULE_INFO.get(r.id, ("warning", "no", ""))
        out.append({"id": r.id, "title": r.title, "category": r.id.split("-")[0], "severity": sev,
                    "blocks_export": blocks == "yes", "why": why,
                    "detail": " ".join((r.fn.__doc__ or "").split())})
    return out
