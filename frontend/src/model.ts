// Pure helpers for the studio. No React, no DOM: everything here is unit-tested with vitest.

export type Props = Record<string, unknown>;
export interface GNode { id: string; kind: string; name: string; properties: Props }
export interface GEdge { id: string; kind: EdgeKind; source: string; target: string; properties: Props }
export interface Requirement {
  id: string; node: string; members: string[]; k: number;
  capacity_needed?: number; routing?: "load_balanced";
}
export interface Scenario { id: string; name: string; removed_domains: string[]; removed_nodes: string[] }
export interface Suppression { id: string; rule: string; node: string | null; reason: string; expires: string }
export interface Graph {
  schema_version: 1; nodes: GNode[]; edges: GEdge[]; requirements: Requirement[]; scenarios: Scenario[];
  suppressions?: Suppression[];
}
export interface Layout { positions: Record<string, { x: number; y: number }> }

export interface PropSpec { type: string; required: boolean }
export interface KindSpec {
  kind: string; label: string; role: string; scope: string; exportable: boolean; export: string | null;
  address: string | null; attaches_to: string[]; associates_with: string[]; owns: string[];
  parent_required: boolean; owner_required: boolean; prefix_limits: [number, number] | null;
  reserved_addresses: number; description: string; reference: string; parents: string[];
  properties: Record<string, PropSpec>; provider: string;
}
export interface CatalogSummary {
  digest: string;
  providers: Record<string, { catalog_version: string; regions: Record<string, string[]>; kinds: Omit<KindSpec, "provider">[] }>;
}

export const EDGE_KINDS = ["contains", "associates", "attaches", "owns", "links", "traffic"] as const;
export type EdgeKind = (typeof EDGE_KINDS)[number];

export const NODE_W = 200;
export const NODE_H = 64;
export const PAD = 24;
export const HEADER = 40;
export const GAP = 24;

export function emptyGraph(): Graph {
  return { schema_version: 1, nodes: [], edges: [], requirements: [], scenarios: [] };
}

export function indexKinds(cat: CatalogSummary): Record<string, KindSpec> {
  const out: Record<string, KindSpec> = {};
  for (const [provider, p] of Object.entries(cat.providers)) {
    for (const k of p.kinds) out[k.kind] = { ...k, provider };
  }
  return out;
}

/** Parent of each node through "contains" edges. */
export function parents(graph: Graph): Record<string, string> {
  const out: Record<string, string> = {};
  for (const e of graph.edges) if (e.kind === "contains") out[e.target] = e.source;
  return out;
}

export function children(graph: Graph): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const [child, parent] of Object.entries(parents(graph))) (out[parent] ??= []).push(child);
  return out;
}

export function ancestors(graph: Graph, id: string): string[] {
  const par = parents(graph);
  const out: string[] = [];
  let cur = par[id];
  const seen = new Set<string>();
  while (cur && !seen.has(cur)) { out.push(cur); seen.add(cur); cur = par[cur]; }
  return out;
}

export function descendants(graph: Graph, id: string): string[] {
  const kids = children(graph);
  const out: string[] = [];
  const stack = [...(kids[id] ?? [])];
  while (stack.length) {
    const n = stack.pop()!;
    out.push(n);
    stack.push(...(kids[n] ?? []));
  }
  return out;
}

/** Depth-first order so parents always come before their children (React Flow needs this). */
export function parentFirstOrder(graph: Graph): string[] {
  const par = parents(graph);
  const kids = children(graph);
  const roots = graph.nodes.filter(n => !par[n.id]).map(n => n.id).sort();
  const out: string[] = [];
  const visit = (id: string) => { out.push(id); for (const c of (kids[id] ?? []).sort()) visit(c); };
  roots.forEach(visit);
  // Nodes caught in a containment cycle (invalid, but possible in a draft) still get drawn.
  for (const n of graph.nodes) if (!out.includes(n.id)) out.push(n.id);
  return out;
}

export interface Box { x: number; y: number; w: number; h: number }

/** Absolute boxes for every node: leaves are fixed cards, containers wrap their descendants. */
export function boxes(graph: Graph, layout: Layout): Record<string, Box> {
  const kids = children(graph);
  const out: Record<string, Box> = {};
  const pos = (id: string) => layout.positions[id] ?? { x: 0, y: 0 };
  const visit = (id: string, guard: Set<string>): Box => {
    if (out[id]) return out[id];
    const p = pos(id);
    let x1 = p.x, y1 = p.y, x2 = p.x + NODE_W, y2 = p.y + NODE_H;
    for (const c of kids[id] ?? []) {
      if (guard.has(c)) continue;
      const b = visit(c, new Set([...guard, c]));
      x1 = Math.min(x1, b.x - PAD); y1 = Math.min(y1, b.y - HEADER);
      x2 = Math.max(x2, b.x + b.w + PAD); y2 = Math.max(y2, b.y + b.h + PAD);
    }
    out[id] = { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
    return out[id];
  };
  for (const n of graph.nodes) visit(n.id, new Set([n.id]));
  return out;
}

/** Which relation kinds the catalog allows from `a` to `b`, in the order the UI offers them. */
export function allowedEdgeKinds(a: KindSpec | undefined, b: KindSpec | undefined): EdgeKind[] {
  if (!a || !b) return [];
  const out: EdgeKind[] = [];
  if (b.parents.includes(a.kind)) out.push("contains");
  if (a.attaches_to.includes(b.kind)) out.push("attaches");
  if (a.associates_with.includes(b.kind)) out.push("associates");
  if (a.owns.includes(b.kind)) out.push("owns");
  if (a.role === "network" && b.role === "network" && a.kind !== "" && a !== b) out.push("links");
  const flows = new Set(["workload", "service", "external"]);
  if (flows.has(a.role) && flows.has(b.role) && b.role !== "external") out.push("traffic");
  return out;
}

/** The container a new node should go into: the selected node if it can hold the kind, else one of its ancestors. */
export function containerFor(graph: Graph, kinds: Record<string, KindSpec>, kind: string, selected: string | null): string | null {
  const spec = kinds[kind];
  if (!spec || !selected) return null;
  const chain = [selected, ...ancestors(graph, selected)];
  for (const id of chain) {
    const n = graph.nodes.find(x => x.id === id);
    if (n && spec.parents.includes(n.kind)) return id;
  }
  return null;
}

export function defaultProperties(spec: KindSpec, graph: Graph, parentId: string | null, regionHint: string | null): Props {
  const props: Props = {};
  for (const [name, p] of Object.entries(spec.properties)) {
    if (!p.required) continue;
    if (p.type === "region" || p.type === "domain") props[name] = regionHint ?? "";
    else if (p.type === "zone") props[name] = regionHint ? `${regionHint}a` : "";
    else if (p.type === "cidr") props[name] = parentId ? "" : "10.0.0.0/16";
    else if (p.type === "number") props[name] = 1;
    else if (p.type === "ingress_rules") props[name] = [];
    else props[name] = "";
  }
  void graph;
  return props;
}

export function uniqueName(graph: Graph, base: string): string {
  const taken = new Set(graph.nodes.map(n => n.name));
  const clean = base.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "node";
  if (!taken.has(clean)) return clean;
  for (let i = 2; ; i++) if (!taken.has(`${clean}-${i}`)) return `${clean}-${i}`;
}

// ---- CIDR helpers (display hints only; the server is the authority) ------------------------
export function parseCidr(text: string): { start: number; end: number; len: number } | null {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/.exec(text.trim());
  if (!m) return null;
  const parts = m.slice(1, 5).map(Number);
  const len = Number(m[5]);
  if (parts.some(p => p > 255) || len > 32) return null;
  const ip = ((parts[0] << 24) >>> 0) + (parts[1] << 16) + (parts[2] << 8) + parts[3];
  const size = 2 ** (32 - len);
  if (ip % size !== 0) return null;
  return { start: ip, end: ip + size - 1, len };
}

export function cidrInfo(text: string, reserved = 0): string {
  const p = parseCidr(text);
  if (!p) return "not a network address like 10.0.1.0/24";
  const total = p.end - p.start + 1;
  const usable = Math.max(0, total - reserved);
  return `${total.toLocaleString("en-US")} addresses` + (reserved ? `, ${usable.toLocaleString("en-US")} usable` : "");
}

export function cidrOverlaps(a: string, b: string): boolean {
  const x = parseCidr(a), y = parseCidr(b);
  return !!x && !!y && x.start <= y.end && y.start <= x.end;
}

// ---- findings -------------------------------------------------------------------------------
export interface Finding {
  rule: string; status: string; severity: string; message: string; nodes: string[];
  remediation: string; blocks_export: boolean; evidence: Record<string, unknown>;
  suppressed?: { id: string; reason: string; expires: string };
}

const RANK: Record<string, number> = { FAIL: 3, ERROR: 3, UNKNOWN: 2, ACCEPTED: 1, PASS: 0 };

export function worstByNode(findings: Finding[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const f of findings) {
    const status = f.suppressed ? "ACCEPTED" : f.status;
    for (const n of f.nodes) if ((RANK[status] ?? 0) > (RANK[out[n]] ?? -1)) out[n] = status;
  }
  return out;
}

export interface FindingFilter { severity: string; status: string; text: string; showAccepted: boolean }

export function filterFindings(findings: Finding[], f: FindingFilter, names: Record<string, string>): Finding[] {
  const q = f.text.trim().toLowerCase();
  return findings.filter(x =>
    (f.severity === "all" || x.severity === f.severity) &&
    (f.status === "all" || x.status === f.status) &&
    (f.showAccepted || !x.suppressed) &&
    (!q || x.rule.toLowerCase().includes(q) || x.message.toLowerCase().includes(q) ||
      x.nodes.some(n => (names[n] ?? "").toLowerCase().includes(q))));
}

// ---- undo / redo --------------------------------------------------------------------------
export interface Snapshot { graph: Graph; layout: Layout }

export class History {
  private past: string[] = [];
  private future: string[] = [];
  constructor(private limit = 100) {}
  push(s: Snapshot): void {
    const v = JSON.stringify(s);
    if (this.past[this.past.length - 1] === v) return;
    this.past.push(v);
    if (this.past.length > this.limit) this.past.shift();
    this.future = [];
  }
  undo(current: Snapshot): Snapshot | null {
    const prev = this.past.pop();
    if (prev === undefined) return null;
    this.future.push(JSON.stringify(current));
    return JSON.parse(prev);
  }
  redo(current: Snapshot): Snapshot | null {
    const next = this.future.pop();
    if (next === undefined) return null;
    this.past.push(JSON.stringify(current));
    return JSON.parse(next);
  }
  get canUndo() { return this.past.length > 0; }
  get canRedo() { return this.future.length > 0; }
  clear() { this.past = []; this.future = []; }
}

// ---- edits (all return new objects) -----------------------------------------------------------
export function removeNode(graph: Graph, id: string): Graph {
  const gone = new Set([id, ...descendants(graph, id)]);
  return {
    ...graph,
    nodes: graph.nodes.filter(n => !gone.has(n.id)),
    edges: graph.edges.filter(e => !gone.has(e.source) && !gone.has(e.target)),
    requirements: graph.requirements
      .filter(r => !gone.has(r.node))
      .map(r => ({ ...r, members: r.members.filter(m => !gone.has(m)) }))
      .filter(r => r.members.length > 0)
      .map(r => ({ ...r, k: Math.min(r.k, r.members.length) })),
    scenarios: graph.scenarios.map(s => ({ ...s, removed_nodes: s.removed_nodes.filter(n => !gone.has(n)) })),
    suppressions: (graph.suppressions ?? []).filter(s => !s.node || !gone.has(s.node)),
  };
}

/** Move a node and everything inside it by the same offset (layout stores absolute positions). */
export function moveWithDescendants(graph: Graph, layout: Layout, id: string, dx: number, dy: number): Layout {
  const ids = [id, ...descendants(graph, id)];
  const positions = { ...layout.positions };
  for (const n of ids) {
    const p = positions[n] ?? { x: 0, y: 0 };
    positions[n] = { x: Math.round(p.x + dx), y: Math.round(p.y + dy) };
  }
  return { positions };
}

export function cleanGraph(graph: Graph): Graph {
  // Drop an empty suppressions list so unchanged designs keep their semantic hash.
  const g = { ...graph };
  if (!g.suppressions || g.suppressions.length === 0) delete g.suppressions;
  return g;
}

/** A starting usage file for the cost tab: one line per priced component, 730 hours a month. */
export function exampleAssumptions(graph: Graph, kinds: Record<string, KindSpec>) {
  const sku: Record<string, string> = {
    "generic.service": "app.medium", "generic.database": "db.medium", "generic.load_balancer": "lb.standard",
    "aws.vm": "vm.small",
  };
  const lines = graph.nodes
    .filter(n => sku[n.kind] && kinds[n.kind])
    .sort((a, b) => a.name.localeCompare(b.name))
    .map(n => ({ key: `${n.name} compute`, node: n.name, category: n.kind.endsWith("load_balancer") ? "fixed" : "compute",
                 sku: sku[n.kind], count: 1, quantity: "730", unit: "hour" }));
  return { schema_version: 1, name: "Steady month", period: "month", lines };
}

export function suppressionFor(f: Finding, reason: string, expires: string, id: string): Suppression {
  return { id, rule: f.rule, node: f.nodes.length === 1 ? f.nodes[0] : null, reason, expires };
}
