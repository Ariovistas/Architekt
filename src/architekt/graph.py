"""Typed architecture graph.

The graph is the source of truth. Canvas positions live in a separate layout document, so moving
boxes around never changes validation, scenarios, cost or generated code.

``parse_graph`` rejects documents that are structurally broken (dangling references, a subnet inside
a VM, containment cycles, duplicate IDs). Those never get stored. Softer problems such as a bad CIDR
or a missing property are accepted and reported as diagnostics by the validation engine, so the
user can see and fix them on the canvas.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from .canonical import canonical_dumps, digest
from .catalog import Catalog, KindSpec
from .errors import InvalidInput

SCHEMA_VERSION = 1
MAX_NODES = 500
MAX_EDGES = 2000
MAX_REQUIREMENTS = 500
MAX_SCENARIOS = 20
MAX_SUPPRESSIONS = 200
EDGE_KINDS = ("contains", "associates", "attaches", "owns", "links", "traffic")
ROUTING_ASSUMPTIONS = ("load_balanced",)

_NAME_BAD = re.compile(r"[\x00-\x1f\x7f]")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
_RULE_RE = re.compile(r"^[A-Z]{2,6}-\d{3}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    name: str
    properties: dict[str, Any]

    @property
    def provider(self) -> str:
        return self.kind.split(".", 1)[0]

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "name": self.name, "properties": self.properties}


@dataclass(frozen=True)
class Edge:
    id: str
    kind: str
    source: str
    target: str
    properties: dict[str, Any]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "source": self.source,
            "target": self.target,
            "properties": self.properties,
        }


@dataclass(frozen=True)
class Requirement:
    """Node ``node`` needs at least ``k`` of ``members`` to be up (a k-of-n dependency group)."""

    id: str
    node: str
    members: tuple[str, ...]
    k: int
    capacity_needed: Decimal | None = None
    routing: str | None = None

    def to_dict(self) -> dict:
        out: dict = {"id": self.id, "node": self.node, "members": list(self.members), "k": self.k}
        if self.capacity_needed is not None:
            out["capacity_needed"] = _number_out(self.capacity_needed)
        if self.routing is not None:
            out["routing"] = self.routing
        return out


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    removed_domains: tuple[str, ...]
    removed_nodes: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "removed_domains": sorted(self.removed_domains),
            "removed_nodes": sorted(self.removed_nodes),
        }


@dataclass(frozen=True)
class Suppression:
    """An accepted, time-limited exception for one non-blocking finding.

    Blockers can never be suppressed, and an expired suppression stops hiding its finding.
    """

    id: str
    rule: str
    node: str | None
    reason: str
    expires: str  # ISO date, inclusive

    def to_dict(self) -> dict:
        out = {"id": self.id, "rule": self.rule, "reason": self.reason, "expires": self.expires}
        if self.node is not None:
            out["node"] = self.node
        return out


@dataclass
class Graph:
    nodes: dict[str, Node]
    edges: list[Edge]
    requirements: list[Requirement] = field(default_factory=list)
    scenarios: list[Scenario] = field(default_factory=list)
    suppressions: list[Suppression] = field(default_factory=list)
    # Indexes built by parse_graph.
    parent: dict[str, str] = field(default_factory=dict)
    children: dict[str, list[str]] = field(default_factory=dict)
    owner: dict[str, str] = field(default_factory=dict)

    # ---- serialisation -------------------------------------------------
    def to_dict(self) -> dict:
        out = {
            "schema_version": SCHEMA_VERSION,
            "nodes": [self.nodes[k].to_dict() for k in sorted(self.nodes)],
            "edges": [e.to_dict() for e in sorted(self.edges, key=lambda e: e.id)],
            "requirements": [r.to_dict() for r in sorted(self.requirements, key=lambda r: r.id)],
            "scenarios": [s.to_dict() for s in sorted(self.scenarios, key=lambda s: s.id)],
        }
        if self.suppressions:  # omitted when empty so older designs keep their hashes
            out["suppressions"] = [s.to_dict() for s in sorted(self.suppressions, key=lambda s: s.id)]
        return out

    def canonical_json(self) -> str:
        return canonical_dumps(self.to_dict())

    def semantic_hash(self) -> str:
        return digest(self.to_dict())

    # ---- queries ---------------------------------------------------------
    def edges_of(self, kind: str) -> list[Edge]:
        return [e for e in self.edges if e.kind == kind]

    def ancestors(self, node_id: str) -> list[str]:
        out = []
        cur = self.parent.get(node_id)
        while cur is not None:
            out.append(cur)
            cur = self.parent.get(cur)
        return out

    def inherited(self, node_id: str, prop: str) -> Any:
        """Property value on the node or the nearest container that sets it."""
        for nid in [node_id, *self.ancestors(node_id)]:
            value = self.nodes[nid].properties.get(prop)
            if value not in (None, ""):
                return value
        return None

    def attached_policies(self, node_id: str) -> list[str]:
        return sorted(e.source for e in self.edges if e.kind == "attaches" and e.target == node_id)


def _number_out(value: Decimal) -> int | str:
    if value == value.to_integral_value():
        return int(value)
    return format(value.normalize(), "f")


def normalise_number(value: Any) -> Decimal | None:
    """Accept int, Decimal or a decimal string; refuse bool and anything non-finite."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, (Decimal, str)):
        try:
            d = Decimal(str(value).strip())
        except InvalidOperation:
            return None
        if not d.is_finite():
            return None
        return d
    return None


def _clean_value(value: Any, path: str) -> Any:
    """Normalise JSON values: non-integer numbers become decimal strings (exact and hash-stable)."""
    if isinstance(value, float):
        raise InvalidInput("binary floating point numbers are not accepted; use a decimal string", path=path)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidInput("non-finite number", path=path)
        return _number_out(value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise InvalidInput("object keys must be strings", path=path)
            out[k] = _clean_value(v, f"{path}.{k}")
        return out
    if isinstance(value, list):
        return [_clean_value(v, f"{path}[{i}]") for i, v in enumerate(value)]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise InvalidInput(f"unsupported value type {type(value).__name__}", path=path)


def _uuid(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise InvalidInput("id must be a UUID string", path=path, code="bad_id")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise InvalidInput(f"id {value!r} is not a UUID", path=path, code="bad_id") from exc
    if str(parsed) != value:
        raise InvalidInput(f"id {value!r} must be a lowercase canonical UUID", path=path, code="bad_id")
    return value


def _name(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidInput("name must be a non-empty string", path=path)
    if len(value) > 80 or _NAME_BAD.search(value):
        raise InvalidInput("name must be at most 80 printable characters", path=path)
    return value


def _check_keys(obj: Any, allowed: set[str], required: set[str], path: str) -> dict:
    if not isinstance(obj, dict):
        raise InvalidInput("expected an object", path=path)
    unknown = set(obj) - allowed
    if unknown:
        # Never drop unknown fields silently: a later version might depend on them.
        raise InvalidInput(f"unknown fields {sorted(unknown)}", path=path, code="unknown_field")
    missing = required - set(obj)
    if missing:
        raise InvalidInput(f"missing fields {sorted(missing)}", path=path, code="missing_field")
    return obj


def _edge_allowed(kind: str, src: KindSpec, dst: KindSpec) -> str | None:
    """Return an error message if an edge kind is not allowed between two known kinds."""
    if kind == "contains":
        if src.kind not in dst.parents:
            return f"{dst.label} ({dst.kind}) cannot be placed inside {src.label} ({src.kind})"
    elif kind == "attaches":
        if dst.kind not in src.attaches_to:
            return f"{src.kind} cannot be attached to {dst.kind}"
    elif kind == "associates":
        if dst.kind not in src.associates_with:
            return f"{src.kind} cannot be associated with {dst.kind}"
    elif kind == "owns":
        if dst.kind not in src.owns:
            return f"{src.kind} cannot own {dst.kind}"
    elif kind == "links" and (src.role != "network" or dst.role != "network"):
        return "links connect two networks"
    return None


def parse_graph(doc: Any, catalog: Catalog) -> Graph:
    """Validate structure and build an indexed graph. Raises InvalidInput; never partially succeeds."""
    doc = _check_keys(doc, {"schema_version", "nodes", "edges", "requirements", "scenarios", "suppressions"},
                      {"schema_version", "nodes"}, "$")
    if doc["schema_version"] != SCHEMA_VERSION:
        raise InvalidInput(f"unsupported schema_version {doc['schema_version']!r}", path="$.schema_version", code="bad_version")
    raw_nodes = doc.get("nodes") or []
    raw_edges = doc.get("edges") or []
    raw_reqs = doc.get("requirements") or []
    raw_scen = doc.get("scenarios") or []
    raw_sup = doc.get("suppressions") or []
    for name, value in (("nodes", raw_nodes), ("edges", raw_edges), ("requirements", raw_reqs), ("scenarios", raw_scen),
                        ("suppressions", raw_sup)):
        if not isinstance(value, list):
            raise InvalidInput(f"{name} must be a list", path=f"$.{name}")
    if len(raw_nodes) > MAX_NODES:
        raise InvalidInput(f"more than {MAX_NODES} nodes", path="$.nodes", code="too_large")
    if len(raw_edges) > MAX_EDGES:
        raise InvalidInput(f"more than {MAX_EDGES} edges", path="$.edges", code="too_large")
    if len(raw_reqs) > MAX_REQUIREMENTS:
        raise InvalidInput(f"more than {MAX_REQUIREMENTS} requirements", path="$.requirements", code="too_large")
    if len(raw_scen) > MAX_SCENARIOS:
        raise InvalidInput(f"more than {MAX_SCENARIOS} scenarios", path="$.scenarios", code="too_large")
    if len(raw_sup) > MAX_SUPPRESSIONS:
        raise InvalidInput(f"more than {MAX_SUPPRESSIONS} suppressions", path="$.suppressions", code="too_large")

    seen_ids: set[str] = set()

    def claim(id_: str, path: str) -> None:
        if id_ in seen_ids:
            raise InvalidInput(f"duplicate id {id_}", path=path, code="duplicate_id")
        seen_ids.add(id_)

    nodes: dict[str, Node] = {}
    for i, raw in enumerate(raw_nodes):
        p = f"$.nodes[{i}]"
        _check_keys(raw, {"id", "kind", "name", "properties"}, {"id", "kind", "name"}, p)
        nid = _uuid(raw["id"], p + ".id")
        claim(nid, p + ".id")
        kind = raw["kind"]
        if not isinstance(kind, str) or not _KIND_RE.match(kind):
            raise InvalidInput(f"kind {kind!r} is not of the form provider.type", path=p + ".kind")
        props = raw.get("properties") or {}
        if not isinstance(props, dict):
            raise InvalidInput("properties must be an object", path=p + ".properties")
        nodes[nid] = Node(nid, kind, _name(raw["name"], p + ".name"), _clean_value(props, p + ".properties"))

    edges: list[Edge] = []
    seen_links: set[tuple[str, str, str]] = set()
    parent: dict[str, str] = {}
    owner: dict[str, str] = {}
    for i, raw in enumerate(raw_edges):
        p = f"$.edges[{i}]"
        _check_keys(raw, {"id", "kind", "source", "target", "properties"}, {"id", "kind", "source", "target"}, p)
        eid = _uuid(raw["id"], p + ".id")
        claim(eid, p + ".id")
        kind = raw["kind"]
        if kind not in EDGE_KINDS:
            raise InvalidInput(f"edge kind must be one of {list(EDGE_KINDS)}", path=p + ".kind")
        src, dst = raw["source"], raw["target"]
        for end, val in (("source", src), ("target", dst)):
            if val not in nodes:
                raise InvalidInput(f"{end} {val!r} does not reference a node in this revision", path=f"{p}.{end}", code="dangling_reference")
        if src == dst:
            raise InvalidInput("an edge cannot connect a node to itself", path=p)
        key = (kind, src, dst)
        if key in seen_links:
            raise InvalidInput("duplicate edge with the same kind and endpoints", path=p, code="duplicate_edge")
        seen_links.add(key)
        sk, dk = catalog.kind(nodes[src].kind), catalog.kind(nodes[dst].kind)
        if sk is not None and dk is not None:
            problem = _edge_allowed(kind, sk, dk)
            if problem:
                raise InvalidInput(problem, path=p, code="invalid_edge")
        if kind == "contains":
            if dst in parent:
                raise InvalidInput("a node can have only one container", path=p, code="multiple_parents")
            parent[dst] = src
        if kind == "owns":
            if dst in owner:
                raise InvalidInput("a node can have only one owner", path=p, code="multiple_owners")
            owner[dst] = src
        props = raw.get("properties") or {}
        if not isinstance(props, dict):
            raise InvalidInput("properties must be an object", path=p + ".properties")
        edges.append(Edge(eid, kind, src, dst, _clean_value(props, p + ".properties")))

    # Containment must be a forest.
    for start in parent:
        seen = {start}
        cur = parent.get(start)
        while cur is not None:
            if cur in seen:
                raise InvalidInput("containment cycle", path="$.edges", code="containment_cycle")
            seen.add(cur)
            cur = parent.get(cur)

    reqs: list[Requirement] = []
    for i, raw in enumerate(raw_reqs):
        p = f"$.requirements[{i}]"
        _check_keys(raw, {"id", "node", "members", "k", "capacity_needed", "routing"}, {"id", "node", "members", "k"}, p)
        rid = _uuid(raw["id"], p + ".id")
        claim(rid, p + ".id")
        if raw["node"] not in nodes:
            raise InvalidInput("node does not exist", path=p + ".node", code="dangling_reference")
        members = raw["members"]
        if not isinstance(members, list) or not members:
            raise InvalidInput("members must be a non-empty list", path=p + ".members")
        if len(set(members)) != len(members):
            raise InvalidInput("members must be unique", path=p + ".members")
        for m in members:
            if m not in nodes:
                raise InvalidInput(f"member {m!r} does not exist", path=p + ".members", code="dangling_reference")
        if raw["node"] in members:
            raise InvalidInput("a node cannot depend on itself", path=p + ".members")
        k = raw["k"]
        if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= len(members):
            raise InvalidInput("k must be an integer between 1 and the number of members", path=p + ".k")
        cap = None
        if raw.get("capacity_needed") is not None:
            cap = normalise_number(raw["capacity_needed"])
            if cap is None or cap < 0:
                raise InvalidInput("capacity_needed must be a non-negative number", path=p + ".capacity_needed")
        routing = raw.get("routing")
        if routing is not None and routing not in ROUTING_ASSUMPTIONS:
            raise InvalidInput(f"routing must be one of {list(ROUTING_ASSUMPTIONS)}", path=p + ".routing")
        reqs.append(Requirement(rid, raw["node"], tuple(members), k, cap, routing))

    scenarios: list[Scenario] = []
    for i, raw in enumerate(raw_scen):
        p = f"$.scenarios[{i}]"
        _check_keys(raw, {"id", "name", "removed_domains", "removed_nodes"}, {"id", "name"}, p)
        sid = _uuid(raw["id"], p + ".id")
        claim(sid, p + ".id")
        domains = raw.get("removed_domains") or []
        removed = raw.get("removed_nodes") or []
        if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
            raise InvalidInput("removed_domains must be a list of strings", path=p + ".removed_domains")
        if not isinstance(removed, list) or any(r not in nodes for r in removed):
            raise InvalidInput("removed_nodes must reference nodes", path=p + ".removed_nodes", code="dangling_reference")
        scenarios.append(Scenario(sid, _name(raw["name"], p + ".name"), tuple(domains), tuple(removed)))

    sups: list[Suppression] = []
    for i, raw in enumerate(raw_sup):
        p = f"$.suppressions[{i}]"
        _check_keys(raw, {"id", "rule", "node", "reason", "expires"}, {"id", "rule", "reason", "expires"}, p)
        sid = _uuid(raw["id"], p + ".id")
        claim(sid, p + ".id")
        if not isinstance(raw["rule"], str) or not _RULE_RE.match(raw["rule"]):
            raise InvalidInput("rule must be a rule id such as SEC-004", path=p + ".rule")
        node_ref = raw.get("node")
        if node_ref is not None and node_ref not in nodes:
            raise InvalidInput("node does not exist", path=p + ".node", code="dangling_reference")
        reason = raw["reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500 or _NAME_BAD.search(reason):
            raise InvalidInput("reason must be 1-500 printable characters", path=p + ".reason")
        expires = raw["expires"]
        if not isinstance(expires, str) or not _DATE_RE.match(expires):
            raise InvalidInput("expires must be a date such as 2027-03-31", path=p + ".expires")
        try:
            date.fromisoformat(expires)
        except ValueError as exc:
            raise InvalidInput("expires is not a real calendar date", path=p + ".expires") from exc
        sups.append(Suppression(sid, raw["rule"], node_ref, reason, expires))

    children: dict[str, list[str]] = {}
    for child, par in parent.items():
        children.setdefault(par, []).append(child)
    for v in children.values():
        v.sort()
    return Graph(nodes, edges, reqs, scenarios, sups, parent, children, owner)


# ---- layout -----------------------------------------------------------------


def parse_layout(doc: Any, graph: Graph) -> dict:
    """Layout is presentation only: positions per node. Unknown node ids are dropped with no effect."""
    if doc is None:
        return {"positions": {}}
    doc = _check_keys(doc, {"positions"}, set(), "$layout")
    positions = doc.get("positions") or {}
    if not isinstance(positions, dict):
        raise InvalidInput("positions must be an object", path="$layout.positions")
    out: dict[str, dict] = {}
    for nid, pos in positions.items():
        if nid not in graph.nodes:
            continue
        pos = _check_keys(pos, {"x", "y"}, {"x", "y"}, f"$layout.positions.{nid}")
        x, y = normalise_number(pos["x"]), normalise_number(pos["y"])
        if x is None or y is None or abs(x) > 100000 or abs(y) > 100000:
            raise InvalidInput("positions must be numbers within +/-100000", path=f"$layout.positions.{nid}")
        out[nid] = {"x": int(x), "y": int(y)}
    return {"positions": dict(sorted(out.items()))}


def layout_hash(layout: dict) -> str:
    return digest(layout)
