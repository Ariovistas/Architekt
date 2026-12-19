import { describe, expect, it } from "vitest";
import {
  allowedEdgeKinds, ancestors, boxes, children, cidrInfo, cidrOverlaps, cleanGraph, containerFor, defaultProperties,
  descendants, emptyGraph, exampleAssumptions, filterFindings, History, indexKinds, moveWithDescendants, parentFirstOrder,
  parents, parseCidr, removeNode, suppressionFor, uniqueName, worstByNode, HEADER, NODE_H, NODE_W, PAD,
  type CatalogSummary, type Finding, type Graph, type KindSpec,
} from "../src/model";

const kind = (k: Partial<KindSpec> & { kind: string; role: string }): KindSpec => ({
  label: k.kind, scope: "regional", exportable: true, export: null, address: null, attaches_to: [], associates_with: [],
  owns: [], parent_required: false, owner_required: false, prefix_limits: null, reserved_addresses: 0, description: "",
  reference: "", parents: [], properties: {}, provider: "aws", ...k,
});
const KINDS: Record<string, KindSpec> = {
  "aws.vpc": kind({ kind: "aws.vpc", role: "network", address: "range", properties: { cidr: { type: "cidr", required: true }, region: { type: "region", required: true } } }),
  "aws.subnet": kind({ kind: "aws.subnet", role: "network", parents: ["aws.vpc"], address: "range", reserved_addresses: 5, properties: { cidr: { type: "cidr", required: true }, zone: { type: "zone", required: true } } }),
  "aws.vm": kind({ kind: "aws.vm", role: "workload", parents: ["aws.subnet"], attaches_to: ["aws.sg"], properties: { size: { type: "string", required: true }, count: { type: "number", required: false } } }),
  "aws.sg": kind({ kind: "aws.sg", role: "security", parents: ["aws.vpc"], properties: { ingress: { type: "ingress_rules", required: true } } }),
  "generic.internet": kind({ kind: "generic.internet", role: "external", provider: "generic" }),
  "generic.service": kind({ kind: "generic.service", role: "service", provider: "generic" }),
};

const n = (id: string, k = "aws.vm", name = id) => ({ id, kind: k, name, properties: {} });
const c = (src: string, dst: string, id = `${src}>${dst}`) => ({ id, kind: "contains" as const, source: src, target: dst, properties: {} });
function tree(): Graph {
  return {
    ...emptyGraph(),
    nodes: [n("vpc", "aws.vpc"), n("sub", "aws.subnet"), n("vm1"), n("vm2"), n("sg", "aws.sg")],
    edges: [c("vpc", "sub"), c("sub", "vm1"), c("sub", "vm2"), c("vpc", "sg"),
      { id: "att", kind: "attaches", source: "vm1", target: "sg", properties: {} }],
  };
}

describe("containment", () => {
  it("finds parents and children from contains edges only", () => {
    const g = tree();
    expect(parents(g)).toEqual({ sub: "vpc", vm1: "sub", vm2: "sub", sg: "vpc" });
    expect(children(g).sub.sort()).toEqual(["vm1", "vm2"]);
  });
  it("walks ancestors outward", () => expect(ancestors(tree(), "vm1")).toEqual(["sub", "vpc"]));
  it("collects all descendants", () => expect(descendants(tree(), "vpc").sort()).toEqual(["sg", "sub", "vm1", "vm2"]));
  it("stops on a containment cycle", () => {
    const g = { ...emptyGraph(), nodes: [n("a"), n("b")], edges: [c("a", "b"), c("b", "a")] };
    expect(ancestors(g, "a")).toEqual(["b", "a"]);
    expect(parentFirstOrder(g).sort()).toEqual(["a", "b"]);
  });
  it("orders parents before children", () => {
    const order = parentFirstOrder(tree());
    expect(order.indexOf("vpc")).toBeLessThan(order.indexOf("sub"));
    expect(order.indexOf("sub")).toBeLessThan(order.indexOf("vm1"));
    expect(order).toHaveLength(5);
  });
});

describe("boxes", () => {
  it("gives a leaf the fixed card size", () => {
    const g = { ...emptyGraph(), nodes: [n("x")] };
    expect(boxes(g, { positions: { x: { x: 10, y: 20 } } }).x).toEqual({ x: 10, y: 20, w: NODE_W, h: NODE_H });
  });
  it("wraps a container around its children with padding and a header", () => {
    const g = tree();
    const b = boxes(g, { positions: { vpc: { x: 0, y: 0 }, sub: { x: 40, y: 60 }, vm1: { x: 100, y: 150 }, vm2: { x: 400, y: 150 }, sg: { x: 40, y: 400 } } });
    expect(b.sub.x).toBeLessThanOrEqual(100 - PAD);
    expect(b.sub.y).toBeLessThanOrEqual(150 - HEADER);
    expect(b.sub.x + b.sub.w).toBeGreaterThanOrEqual(400 + NODE_W + PAD);
    expect(b.vpc.x + b.vpc.w).toBeGreaterThanOrEqual(b.sub.x + b.sub.w + PAD);
    expect(b.vpc.y + b.vpc.h).toBeGreaterThanOrEqual(400 + NODE_H + PAD);
  });
  it("treats missing positions as the origin", () => {
    expect(boxes({ ...emptyGraph(), nodes: [n("q")] }, { positions: {} }).q.x).toBe(0);
  });
});

describe("relations", () => {
  it("offers contains for a valid parent", () => expect(allowedEdgeKinds(KINDS["aws.vpc"], KINDS["aws.subnet"])).toContain("contains"));
  it("offers attaches from the catalog", () => expect(allowedEdgeKinds(KINDS["aws.vm"], KINDS["aws.sg"])).toEqual(["attaches"]));
  it("offers traffic from the internet to a service but not back", () => {
    expect(allowedEdgeKinds(KINDS["generic.internet"], KINDS["generic.service"])).toContain("traffic");
    expect(allowedEdgeKinds(KINDS["generic.service"], KINDS["generic.internet"])).not.toContain("traffic");
  });
  it("links two networks", () => expect(allowedEdgeKinds(KINDS["aws.vpc"], { ...KINDS["aws.vpc"] })).toContain("links"));
  it("returns nothing for unknown kinds", () => expect(allowedEdgeKinds(undefined, KINDS["aws.vm"])).toEqual([]));
});

describe("placement", () => {
  it("puts a VM into the selected subnet", () => expect(containerFor(tree(), KINDS, "aws.vm", "sub")).toBe("sub"));
  it("climbs to an ancestor that can hold the kind", () => expect(containerFor(tree(), KINDS, "aws.subnet", "vm1")).toBe("vpc"));
  it("returns null with no selection or no fit", () => {
    expect(containerFor(tree(), KINDS, "aws.vm", null)).toBeNull();
    expect(containerFor(tree(), KINDS, "aws.vpc", "vm1")).toBeNull();
  });
  it("fills required properties only", () => {
    expect(defaultProperties(KINDS["aws.vm"], tree(), "sub", null)).toEqual({ size: "" });
    expect(defaultProperties(KINDS["aws.vpc"], tree(), null, "eu-west-1")).toEqual({ cidr: "10.0.0.0/16", region: "eu-west-1" });
    expect(defaultProperties(KINDS["aws.subnet"], tree(), "vpc", "eu-west-1")).toEqual({ cidr: "", zone: "eu-west-1a" });
    expect(defaultProperties(KINDS["aws.sg"], tree(), "vpc", null)).toEqual({ ingress: [] });
  });
  it("makes unique, safe names", () => {
    const g = { ...emptyGraph(), nodes: [n("1", "aws.vm", "web"), n("2", "aws.vm", "web-2")] };
    expect(uniqueName(g, "Web")).toBe("web-3");
    expect(uniqueName(g, "API Server!")).toBe("api-server");
    expect(uniqueName(g, "***")).toBe("node");
  });
});

describe("CIDR hints", () => {
  it("parses an aligned block", () => expect(parseCidr("10.0.1.0/24")).toEqual({ start: 167772416, end: 167772671, len: 24 }));
  it.each(["10.0.1.5/24", "300.0.0.0/8", "10.0.0.0/33", "fd00::/8", "10.0.0.0", ""])("rejects %s", t => expect(parseCidr(t)).toBeNull());
  it("handles the top of the address space", () => expect(parseCidr("255.255.255.0/24")!.end).toBe(4294967295));
  it("describes size and usable addresses", () => {
    expect(cidrInfo("10.0.0.0/24", 5)).toBe("256 addresses, 251 usable");
    expect(cidrInfo("10.0.0.0/16")).toBe("65,536 addresses");
    expect(cidrInfo("nope")).toMatch(/not a network/);
  });
  it("detects overlap", () => {
    expect(cidrOverlaps("10.0.0.0/16", "10.0.5.0/24")).toBe(true);
    expect(cidrOverlaps("10.0.0.0/24", "10.0.1.0/24")).toBe(false);
    expect(cidrOverlaps("bad", "10.0.0.0/8")).toBe(false);
  });
});

const F = (p: Partial<Finding>): Finding => ({ rule: "NET-001", status: "FAIL", severity: "blocker", message: "m", nodes: [], remediation: "", blocks_export: true, evidence: {}, ...p });

describe("findings", () => {
  it("keeps the worst status per node, counting accepted ones as ACCEPTED", () => {
    const w = worstByNode([F({ nodes: ["a"], status: "UNKNOWN" }), F({ nodes: ["a", "b"] }), F({ nodes: ["c"], suppressed: { id: "s", reason: "r", expires: "2099-01-01" } })]);
    expect(w).toEqual({ a: "FAIL", b: "FAIL", c: "ACCEPTED" });
  });
  it("filters by severity, status, text and accepted", () => {
    const list = [F({ rule: "NET-001", nodes: ["a"] }), F({ rule: "SEC-002", severity: "warning", status: "UNKNOWN", message: "open port" }),
      F({ rule: "RES-002", suppressed: { id: "s", reason: "r", expires: "2099-01-01" } })];
    const base = { severity: "all", status: "all", text: "", showAccepted: true };
    expect(filterFindings(list, base, {})).toHaveLength(3);
    expect(filterFindings(list, { ...base, severity: "warning" }, {}).map(f => f.rule)).toEqual(["SEC-002"]);
    expect(filterFindings(list, { ...base, status: "FAIL" }, {})).toHaveLength(2);
    expect(filterFindings(list, { ...base, text: "PORT" }, {}).map(f => f.rule)).toEqual(["SEC-002"]);
    expect(filterFindings(list, { ...base, text: "web" }, { a: "web-1" }).map(f => f.rule)).toEqual(["NET-001"]);
    expect(filterFindings(list, { ...base, showAccepted: false }, {})).toHaveLength(2);
  });
  it("scopes an accepted risk to one node only when the finding has one", () => {
    expect(suppressionFor(F({ nodes: ["a"] }), "r", "2099-01-01", "id").node).toBe("a");
    expect(suppressionFor(F({ nodes: ["a", "b"] }), "r", "2099-01-01", "id").node).toBeNull();
  });
});

describe("history", () => {
  const snap = (x: number) => ({ graph: emptyGraph(), layout: { positions: { a: { x, y: 0 } } } });
  it("undoes and redoes", () => {
    const h = new History();
    h.push(snap(1)); h.push(snap(2));
    expect(h.undo(snap(3))!.layout.positions.a.x).toBe(2);
    expect(h.undo(snap(2))!.layout.positions.a.x).toBe(1);
    expect(h.undo(snap(1))).toBeNull();
    expect(h.redo(snap(1))!.layout.positions.a.x).toBe(2);
    expect(h.canRedo).toBe(true);
  });
  it("skips duplicate pushes and clears redo on a new edit", () => {
    const h = new History();
    h.push(snap(1)); h.push(snap(1));
    h.undo(snap(2));
    expect(h.canUndo).toBe(false);
    h.push(snap(5));
    expect(h.canRedo).toBe(false);
  });
  it("keeps at most the limit", () => {
    const h = new History(3);
    for (let i = 0; i < 10; i++) h.push(snap(i));
    let count = 0;
    while (h.undo(snap(99))) count++;
    expect(count).toBe(3);
  });
});

describe("edits", () => {
  it("removes a container with everything inside and cleans references", () => {
    const g: Graph = { ...tree(),
      requirements: [{ id: "r", node: "svc", members: ["vm1", "vm2"], k: 2 }, { id: "r2", node: "svc", members: ["vm1"], k: 1 }],
      scenarios: [{ id: "s", name: "x", removed_domains: [], removed_nodes: ["vm1", "sg"] }],
      suppressions: [{ id: "u", rule: "SEC-001", node: "sg", reason: "r", expires: "2099-01-01" }, { id: "u2", rule: "RES-002", node: null, reason: "r", expires: "2099-01-01" }] };
    const sub = removeNode(g, "sub");
    expect(sub.nodes.map(x => x.id).sort()).toEqual(["sg", "vpc"]);
    expect(sub.edges.map(e => e.id)).toEqual(["vpc>sg"]);
    expect(sub.requirements).toEqual([]);
    expect(sub.scenarios[0].removed_nodes).toEqual(["sg"]);
    const all = removeNode(g, "vpc");
    expect(all.nodes).toEqual([]);
    expect(all.suppressions!.map(s => s.id)).toEqual(["u2"]);
  });
  it("lowers k when a member disappears", () => {
    const g: Graph = { ...tree(), requirements: [{ id: "r", node: "x", members: ["vm1", "vm2"], k: 2 }] };
    expect(removeNode(g, "vm2").requirements[0]).toMatchObject({ members: ["vm1"], k: 1 });
  });
  it("moves a container and its contents together", () => {
    const l = moveWithDescendants(tree(), { positions: { vpc: { x: 0, y: 0 }, sub: { x: 10, y: 10 }, vm1: { x: 20, y: 20 } } }, "sub", 5.4, -3);
    expect(l.positions).toEqual({ vpc: { x: 0, y: 0 }, sub: { x: 15, y: 7 }, vm1: { x: 25, y: 17 }, vm2: { x: 5, y: -3 } });
  });
  it("drops an empty suppressions list so hashes stay stable", () => {
    expect("suppressions" in cleanGraph({ ...emptyGraph(), suppressions: [] })).toBe(false);
    expect(cleanGraph({ ...emptyGraph(), suppressions: [{ id: "u", rule: "R", node: null, reason: "r", expires: "2099-01-01" }] }).suppressions).toHaveLength(1);
  });
});

describe("catalog and assumptions", () => {
  it("indexes kinds with their provider", () => {
    const cat: CatalogSummary = { digest: "d", providers: { aws: { catalog_version: "1", regions: {}, kinds: [{ ...KINDS["aws.vm"] }] } } };
    expect(indexKinds(cat)["aws.vm"].provider).toBe("aws");
  });
  it("builds a sorted starting usage file for priced kinds only", () => {
    const g = { ...emptyGraph(), nodes: [n("2", "generic.service", "zeta"), n("1", "generic.service", "alpha"), n("3", "generic.internet", "net")] };
    const a = exampleAssumptions(g, KINDS);
    expect(a.lines.map(l => l.node)).toEqual(["alpha", "zeta"]);
    expect(a.lines[0]).toMatchObject({ sku: "app.medium", quantity: "730", unit: "hour", category: "compute" });
  });
});
