import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  applyNodeChanges, Background, Controls, MiniMap, ReactFlow, ReactFlowProvider, useReactFlow,
  type Connection, type Edge, type Node, type NodeChange, type NodeMouseHandler,
} from "@xyflow/react";
import { api, apiRaw, ApiError } from "./api";
import {
  allowedEdgeKinds, boxes, cleanGraph, containerFor, defaultProperties, emptyGraph, History, indexKinds,
  moveWithDescendants, NODE_H, NODE_W, parentFirstOrder, parents, removeNode, uniqueName, worstByNode,
  type CatalogSummary, type EdgeKind, type Finding, type Graph, type KindSpec, type Layout,
} from "./model";
import { ContainerNode, ResourceNode, type NodeData } from "./nodes";
import { Inspector } from "./Inspector";
import { Tray, type TrayTab } from "./Tray";
import { Palette } from "./Palette";
import { HelpDialog, NewDialog } from "./Dialogs";

const nodeTypes = { resource: ResourceNode, container: ContainerNode };

export interface Project { id: string; title: string; head_revision: string; archived: number }
export interface Revision { id: string; seq: number; message: string; semantic_hash: string; created_at: string;
  graph: Graph; layout: Layout; catalog_digest: string; project_id: string }
export interface Validation { summary: any; rules: any[]; findings: Finding[]; export: any; rules_digest: string;
  engine_version: string; duration_ms: number }

export interface Studio {
  kinds: Record<string, KindSpec>; catalog: CatalogSummary; graph: Graph; layout: Layout;
  project: Project | null; head: Revision | null; dirty: boolean; validation: Validation | null;
  selected: string | null; selectedEdge: string | null; highlight: Set<string>;
}

export function App() {
  return <ReactFlowProvider><Shell /></ReactFlowProvider>;
}

function Shell() {
  const rf = useReactFlow();
  const [catalog, setCatalog] = useState<CatalogSummary | null>(null);
  const kinds = useMemo(() => (catalog ? indexKinds(catalog) : {}), [catalog]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [templates, setTemplates] = useState<any[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [head, setHead] = useState<Revision | null>(null);
  const [graph, setGraph] = useState<Graph>(emptyGraph());
  const [layout, setLayout] = useState<Layout>({ positions: {} });
  const [dirty, setDirty] = useState(false);
  const [validation, setValidation] = useState<Validation | null>(null);
  const [validationIsDraft, setValidationIsDraft] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [highlight, setHighlight] = useState<Set<string>>(new Set());
  const [status, setStatus] = useState<{ text: string; tone: "" | "ok" | "warn" | "bad" }>({ text: "Loading…", tone: "" });
  const [tab, setTab] = useState<TrayTab>("diagnostics");
  const [theme, setTheme] = useState<string>(() => localStorage.getItem("architekt-theme") || "graphite");
  const [listView, setListView] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [showHelp, setShowHelp] = useState(false);
  const [drift, setDrift] = useState<any>(null);
  const [draftOffer, setDraftOffer] = useState<{ graph: Graph; layout: Layout } | null>(null);
  const [edgeChoice, setEdgeChoice] = useState<{ conn: Connection; kinds: EdgeKind[] } | null>(null);
  const history = useRef(new History());
  const [, force] = useState(0);

  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem("architekt-theme", theme); }, [theme]);

  const say = (text: string, tone: "" | "ok" | "warn" | "bad" = "") => setStatus({ text, tone });
  const fail = (e: unknown) => say(e instanceof ApiError ? `${e.message}` : String(e), "bad");

  // ---- loading ----------------------------------------------------------------------------
  const loadProjects = useCallback(async () => {
    const r = await api<{ projects: Project[] }>("GET", "/v1/projects");
    setProjects(r.projects);
    return r.projects;
  }, []);

  const openProject = useCallback(async (pid: string) => {
    const view = await api("GET", `/v1/projects/${pid}`);
    setProject(view.project);
    setHead(view.head);
    setGraph(view.head.graph);
    setLayout(view.head.layout);
    setDirty(false);
    setSelected(null);
    setSelectedEdge(null);
    setHighlight(new Set());
    history.current.clear();
    localStorage.setItem("architekt-last-project", pid);
    setDrift(view.catalog_drift ? await api("GET", `/v1/projects/${pid}/catalog-drift`) : null);
    const saved = localStorage.getItem(`architekt-draft-${pid}`);
    if (saved) {
      try {
        const d = JSON.parse(saved);
        setDraftOffer(d.head === view.head.id ? { graph: d.graph, layout: d.layout } : null);
        if (d.head !== view.head.id) localStorage.removeItem(`architekt-draft-${pid}`);
      } catch { localStorage.removeItem(`architekt-draft-${pid}`); }
    } else setDraftOffer(null);
    const v = await api("POST", `/v1/revisions/${view.head.id}/analyses`, { kind: "validation" });
    setValidation(v.result);
    setValidationIsDraft(false);
    say(`Opened “${view.project.title}”, revision ${view.head.seq}.`, "ok");
    setTimeout(() => rf.fitView({ padding: 0.15, duration: 200 }), 50);
  }, [rf]);

  useEffect(() => {
    (async () => {
      try {
        const [cat, tpl] = await Promise.all([api<CatalogSummary>("GET", "/v1/catalog"), api("GET", "/v1/templates")]);
        setCatalog(cat);
        setTemplates(tpl.templates);
        const ps = await loadProjects();
        const last = localStorage.getItem("architekt-last-project");
        const pick = ps.find(p => p.id === last) ?? ps[0];
        if (pick) await openProject(pick.id);
        else { say("No designs yet. Create one from a template.", ""); setShowNew(true); }
      } catch (e) { fail(e); }
    })();
  }, [loadProjects, openProject]);

  // ---- editing ------------------------------------------------------------------------------
  const commit = useCallback((g: Graph, l: Layout, note?: string) => {
    history.current.push({ graph, layout });
    setGraph(g);
    setLayout(l);
    setDirty(true);
    setValidationIsDraft(true);
    if (project && head) localStorage.setItem(`architekt-draft-${project.id}`, JSON.stringify({ head: head.id, graph: g, layout: l }));
    if (note) say(note, "warn");
    else say("Unsaved changes. Checks show the draft until you save.", "warn");
  }, [graph, layout, project, head]);

  // Draft validation, debounced.
  useEffect(() => {
    if (!dirty || !catalog) return;
    const t = setTimeout(async () => {
      try {
        const v = await api("POST", "/v1/validate-draft", { graph: cleanGraph(graph) });
        setValidation(v);
        setValidationIsDraft(true);
      } catch (e) {
        if (e instanceof ApiError && e.status === 422) say(`Draft cannot be checked yet: ${e.message}`, "bad");
      }
    }, 350);
    return () => clearTimeout(t);
  }, [graph, dirty, catalog]);

  const undo = () => { const s = history.current.undo({ graph, layout }); if (s) { setGraph(s.graph); setLayout(s.layout); setDirty(true); force(x => x + 1); } };
  const redo = () => { const s = history.current.redo({ graph, layout }); if (s) { setGraph(s.graph); setLayout(s.layout); setDirty(true); force(x => x + 1); } };

  const save = useCallback(async () => {
    if (!project || !head) return;
    try {
      const rev = await api<Revision>("POST", `/v1/projects/${project.id}/revisions`,
        { expected_head: head.id, graph: cleanGraph(graph), layout, message: "Saved from the studio" });
      localStorage.removeItem(`architekt-draft-${project.id}`);
      setHead(rev);
      setProject({ ...project, head_revision: rev.id });
      setDirty(false);
      const v = await api("POST", `/v1/revisions/${rev.id}/analyses`, { kind: "validation" });
      setValidation(v.result);
      setValidationIsDraft(false);
      say(`Saved revision ${rev.seq}. ${v.result.summary.blockers} blocker(s), ${v.result.summary.warnings} warning(s).`,
        v.result.summary.blockers ? "warn" : "ok");
    } catch (e) {
      if (e instanceof ApiError && e.code === "revision_conflict") say("Someone saved a newer revision in another tab. Reload the project before saving.", "bad");
      else fail(e);
    }
  }, [project, head, graph, layout]);

  const addKind = useCallback((kind: string, at?: { x: number; y: number }) => {
    const spec = kinds[kind];
    if (!spec) return;
    const parentId = containerFor(graph, kinds, kind, selected);
    if (spec.parent_required && !parentId) {
      const names = spec.parents.map(p => kinds[p]?.label ?? p).join(" or ");
      say(`${spec.label} goes inside a ${names}. Select one first, then add it.`, "warn");
      return;
    }
    const id = crypto.randomUUID();
    const regionHint = (() => {
      const all = catalog?.providers[spec.provider]?.regions ?? {};
      const fromParent = parentId ? String(graph.nodes.find(n => n.id === parentId)?.properties.region ?? "") : "";
      return fromParent || Object.keys(all)[0] || null;
    })();
    const node = { id, kind, name: uniqueName(graph, spec.label), properties: defaultProperties(spec, graph, parentId, regionHint) };
    const b = boxes(graph, layout);
    let pos = at;
    if (!pos && parentId) {
      const pb = b[parentId];
      pos = { x: pb.x + 24, y: pb.y + pb.h - 8 };
    }
    if (!pos) {
      const right = Object.values(b).reduce((m, x) => Math.max(m, x.x + x.w), 0);
      pos = { x: right + 60, y: 40 };
    }
    const edges = parentId ? [...graph.edges, { id: crypto.randomUUID(), kind: "contains" as const, source: parentId, target: id, properties: {} }] : graph.edges;
    commit({ ...graph, nodes: [...graph.nodes, node], edges }, { positions: { ...layout.positions, [id]: { x: Math.round(pos.x), y: Math.round(pos.y) } } },
      `Added ${node.name}${parentId ? " inside " + graph.nodes.find(n => n.id === parentId)?.name : ""}. Unsaved.`);
    setSelected(id);
    setSelectedEdge(null);
  }, [kinds, graph, layout, selected, catalog, commit]);

  const deleteSelection = useCallback(() => {
    if (selectedEdge) {
      commit({ ...graph, edges: graph.edges.filter(e => e.id !== selectedEdge) }, layout, "Relation removed. Unsaved.");
      setSelectedEdge(null);
    } else if (selected) {
      const name = graph.nodes.find(n => n.id === selected)?.name;
      commit(removeNode(graph, selected), layout, `Removed ${name} and anything inside it. Unsaved.`);
      setSelected(null);
    }
  }, [selected, selectedEdge, graph, layout, commit]);

  const tidy = useCallback(async () => {
    try {
      const r = await api("POST", "/v1/layout", { graph: cleanGraph(graph) });
      commit(graph, { positions: r.positions }, "Tidied the layout. Unsaved; layout never changes the design hash.");
      setTimeout(() => rf.fitView({ padding: 0.15, duration: 250 }), 50);
    } catch (e) { fail(e); }
  }, [graph, commit, rf]);

  // ---- keyboard -----------------------------------------------------------------------------
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const typing = ev.target instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName);
      const mod = ev.ctrlKey || ev.metaKey;
      if (mod && ev.key.toLowerCase() === "s") { ev.preventDefault(); save(); return; }
      if (typing) return;
      if (mod && ev.key.toLowerCase() === "z" && !ev.shiftKey) { ev.preventDefault(); undo(); }
      else if (mod && (ev.key.toLowerCase() === "y" || (ev.key.toLowerCase() === "z" && ev.shiftKey))) { ev.preventDefault(); redo(); }
      else if (ev.key === "Delete" || ev.key === "Backspace") { if (selected || selectedEdge) { ev.preventDefault(); deleteSelection(); } }
      else if (ev.key === "?") setShowHelp(true);
      else if (ev.key === "Escape") { setSelected(null); setSelectedEdge(null); setHighlight(new Set()); }
      else if (ev.key.toLowerCase() === "f") rf.fitView({ padding: 0.15, duration: 200 });
      else if (ev.key.toLowerCase() === "l") setListView(v => !v);
      else if (ev.key.toLowerCase() === "t" && ev.shiftKey) tidy();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => { if (dirty) { e.preventDefault(); } };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  // ---- React Flow mapping ---------------------------------------------------------------------
  const worst = useMemo(() => worstByNode(validation?.findings ?? []), [validation]);
  const { rfNodes, rfEdges } = useMemo(() => {
    const par = parents(graph);
    const b = boxes(graph, layout);
    const hasKids = new Set(Object.values(par));
    const nodes: Node<NodeData>[] = parentFirstOrder(graph).map(id => {
      const n = graph.nodes.find(x => x.id === id)!;
      const box = b[id];
      const p = par[id];
      const pb = p ? b[p] : null;
      const container = hasKids.has(id) || ["network", "owner"].includes(kinds[n.kind]?.role ?? "");
      return {
        id,
        type: container ? "container" : "resource",
        position: { x: box.x - (pb?.x ?? 0), y: box.y - (pb?.y ?? 0) },
        parentId: p,
        data: { node: n, spec: kinds[n.kind], status: worst[id], highlighted: highlight.has(id), dim: highlight.size > 0 && !highlight.has(id) },
        style: container ? { width: Math.max(box.w, NODE_W + 48), height: Math.max(box.h, NODE_H + 64) } : { width: NODE_W, height: NODE_H },
        selected: selected === id,
        zIndex: container ? 0 : 10,
        ariaLabel: `${n.name}, ${kinds[n.kind]?.label ?? n.kind}${worst[id] ? ", " + worst[id] : ""}`,
      };
    });
    const edges: Edge[] = graph.edges.filter(e => e.kind !== "contains").map(e => ({
      id: e.id, source: e.source, target: e.target, label: e.kind === "traffic" && e.properties.port ? `${e.kind} :${e.properties.port}` : e.kind,
      className: `edge-${e.kind}`, selected: selectedEdge === e.id, animated: e.kind === "traffic",
      zIndex: 20,
    }));
    return { rfNodes: nodes, rfEdges: edges };
  }, [graph, layout, kinds, worst, highlight, selected, selectedEdge]);

  // React Flow owns transient state (measured size, drag position); the layout is committed on drop.
  const [flowNodes, setFlowNodes] = useState<Node<NodeData>[]>([]);
  useEffect(() => {
    setFlowNodes(prev => {
      const measured = new Map(prev.map(n => [n.id, n.measured]));
      return rfNodes.map(n => ({ ...n, measured: measured.get(n.id) }));
    });
  }, [rfNodes]);
  const onNodesChange = useCallback((changes: NodeChange<Node<NodeData>>[]) => {
    setFlowNodes(ns => applyNodeChanges(changes.filter(c => c.type !== "remove" && c.type !== "select"), ns));
  }, []);
  const dragStart = useRef<Record<string, { x: number; y: number }>>({});
  const onNodeDragStart = useCallback((_: unknown, _node: Node, nodes: Node[]) => {
    for (const n of nodes) dragStart.current[n.id] = { ...n.position };
  }, []);
  const onNodeDragStop = useCallback((_: unknown, _node: Node, nodes: Node[]) => {
    let next = layout;
    for (const n of nodes) {
      const start = dragStart.current[n.id];
      if (!start) continue;
      const dx = n.position.x - start.x, dy = n.position.y - start.y;
      if (dx || dy) next = moveWithDescendants(graph, next, n.id, dx, dy);
      delete dragStart.current[n.id];
    }
    if (next !== layout) commit(graph, next, "Moved. Layout is saved with the next revision but never changes the design hash.");
  }, [graph, layout, commit]);

  const onConnect = useCallback((conn: Connection) => {
    const a = graph.nodes.find(n => n.id === conn.source), b = graph.nodes.find(n => n.id === conn.target);
    if (!a || !b) return;
    const options = allowedEdgeKinds(kinds[a.kind], kinds[b.kind]).filter(k => k !== "contains");
    if (!options.length) { say(`The catalog has no relation from ${kinds[a.kind]?.label} to ${kinds[b.kind]?.label}.`, "bad"); return; }
    if (options.length === 1) addEdge(conn, options[0]);
    else setEdgeChoice({ conn, kinds: options });
  }, [graph, kinds]);

  const addEdge = (conn: Connection, kind: EdgeKind) => {
    if (graph.edges.some(e => e.kind === kind && e.source === conn.source && e.target === conn.target)) return;
    const e = { id: crypto.randomUUID(), kind, source: conn.source!, target: conn.target!, properties: {} };
    commit({ ...graph, edges: [...graph.edges, e] }, layout, `Added a ${kind} relation. Unsaved.`);
    setSelectedEdge(e.id);
    setSelected(null);
    setEdgeChoice(null);
  };

  const onNodeClick: NodeMouseHandler = (_, n) => { setSelected(n.id); setSelectedEdge(null); };

  const onDrop = (ev: React.DragEvent) => {
    ev.preventDefault();
    const kind = ev.dataTransfer.getData("application/x-architekt-kind");
    if (!kind) return;
    const p = rf.screenToFlowPosition({ x: ev.clientX, y: ev.clientY });
    // Drop into the innermost container under the pointer that can hold this kind.
    const b = boxes(graph, layout);
    const spec = kinds[kind];
    const hits = graph.nodes.filter(n => spec?.parents.includes(n.kind) && b[n.id] &&
      p.x >= b[n.id].x && p.x <= b[n.id].x + b[n.id].w && p.y >= b[n.id].y && p.y <= b[n.id].y + b[n.id].h)
      .sort((x, y) => b[x.id].w * b[x.id].h - b[y.id].w * b[y.id].h);
    if (hits[0]) setSelected(hits[0].id);
    setTimeout(() => addKind(kind, { x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 }), 0);
  };

  const focusNodes = useCallback((ids: string[]) => {
    setHighlight(new Set(ids));
    if (ids[0]) { setSelected(ids[0]); setSelectedEdge(null); }
    const present = ids.filter(id => graph.nodes.some(n => n.id === id));
    if (present.length) setTimeout(() => rf.fitView({ nodes: present.map(id => ({ id })), padding: 0.6, duration: 300, maxZoom: 1.4 }), 20);
  }, [graph, rf]);

  const studio: Studio = { kinds, catalog: catalog!, graph, layout, project, head, dirty, validation, selected, selectedEdge, highlight };

  if (!catalog) return <div className="boot" role="status">{status.text}</div>;

  return (
    <div className="app">
      <header className="toolbar" role="toolbar" aria-label="Studio">
        <span className="brand" aria-label="Architekt">
          <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 21 12 3l9 18H3Z" fill="none" stroke="currentColor" strokeWidth="2" /><path d="M8 15h8" stroke="currentColor" strokeWidth="2" /></svg>
          Architekt
        </span>
        <label className="sr-only" htmlFor="project-select">Project</label>
        <select id="project-select" value={project?.id ?? ""} onChange={e => { if (!dirty || confirm("Discard unsaved changes?")) openProject(e.target.value).catch(fail); }}>
          {projects.map(p => <option key={p.id} value={p.id}>{p.title}</option>)}
        </select>
        <button onClick={() => setShowNew(true)}>New</button>
        <span className="sep" />
        <button onClick={undo} disabled={!history.current.canUndo} title="Undo (Ctrl+Z)">Undo</button>
        <button onClick={redo} disabled={!history.current.canRedo} title="Redo (Ctrl+Shift+Z)">Redo</button>
        <button onClick={tidy} title="Auto-layout (Shift+T)">Tidy</button>
        <button className="primary" onClick={save} disabled={!dirty} title="Save a new revision (Ctrl+S)">Save revision</button>
        <span className="sep" />
        <button aria-pressed={listView} onClick={() => setListView(v => !v)} title="Accessible list view (L)">{listView ? "Canvas" : "List view"}</button>
        <button onClick={() => setTheme(t => (t === "graphite" ? "ivory" : "graphite"))} title="Switch theme">{theme === "graphite" ? "Ivory" : "Graphite"}</button>
        <button onClick={() => setShowHelp(true)} title="Keyboard shortcuts (?)">?</button>
        <span className={`state ${status.tone}`} role="status" aria-live="polite">{status.text}</span>
      </header>

      {drift && drift.drift && (
        <div className="banner warn" role="region" aria-label="Catalog update">
          This design was saved against an older provider catalog. Moving it would add {drift.findings_added?.length ?? 0} and
          clear {drift.findings_removed?.length ?? 0} finding(s); blockers {drift.blockers_before} → {drift.blockers_after}.
          <button onClick={async () => { try { await api("POST", `/v1/projects/${project!.id}/migrate-catalog`, { expected_head: head!.id }); await openProject(project!.id); } catch (e) { fail(e); } }}>Move to current catalog</button>
        </div>
      )}
      {draftOffer && (
        <div className="banner" role="region" aria-label="Unsaved draft">
          You have unsaved changes from an earlier visit.
          <button onClick={() => { commit(draftOffer.graph, draftOffer.layout, "Restored your unsaved draft."); setDraftOffer(null); }}>Restore draft</button>
          <button onClick={() => { localStorage.removeItem(`architekt-draft-${project!.id}`); setDraftOffer(null); }}>Discard</button>
        </div>
      )}

      <main className="layout">
        <Palette catalog={catalog} kinds={kinds} onAdd={k => addKind(k)} selectedKind={selected ? graph.nodes.find(n => n.id === selected)?.kind ?? null : null} />
        <section className="canvas-wrap" aria-label="Design canvas" onDragOver={e => e.preventDefault()} onDrop={onDrop}>
          {listView ? (
            <ListView studio={studio} onSelect={id => { setSelected(id); setSelectedEdge(null); }} worst={worst} />
          ) : (
            <ReactFlow
              nodes={flowNodes} edges={rfEdges} nodeTypes={nodeTypes}
              onNodesChange={onNodesChange} onNodeDragStart={onNodeDragStart} onNodeDragStop={onNodeDragStop}
              onConnect={onConnect} onNodeClick={onNodeClick}
              onEdgeClick={(_, e) => { setSelectedEdge(e.id); setSelected(null); }}
              onPaneClick={() => { setSelected(null); setSelectedEdge(null); }}
              deleteKeyCode={null} fitView minZoom={0.15} maxZoom={2.5} proOptions={{ hideAttribution: true }}
              snapToGrid snapGrid={[8, 8]} elevateNodesOnSelect={false}
            >
              <Background gap={24} size={1} />
              <MiniMap pannable zoomable ariaLabel="Overview map" nodeClassName={n => `mm-${n.type}`} nodeStrokeWidth={2} />
              <Controls showInteractive={false} />
            </ReactFlow>
          )}
          {edgeChoice && (
            <div className="edge-choice" role="dialog" aria-label="Choose relation">
              <p>Which relation?</p>
              {edgeChoice.kinds.map(k => <button key={k} onClick={() => addEdge(edgeChoice.conn, k)}>{k}</button>)}
              <button onClick={() => setEdgeChoice(null)}>Cancel</button>
            </div>
          )}
        </section>
        <Inspector studio={studio} onChange={(g, note) => commit(g, layout, note)} onDelete={deleteSelection} say={say} />
      </main>

      <Tray studio={studio} tab={tab} setTab={setTab} validationIsDraft={validationIsDraft} focusNodes={focusNodes}
        onGraphChange={(g, note) => commit(g, layout, note)} reload={() => project && openProject(project.id)} say={say} fail={fail} />

      {showNew && <NewDialog templates={templates} onClose={() => setShowNew(false)} onCreate={async (title, template, file) => {
        try {
          const p = file ? await apiRaw("/v1/import", file) : await api("POST", "/v1/projects", { title, template: template || undefined });
          await loadProjects();
          await openProject(p.id);
          setShowNew(false);
        } catch (e) { fail(e); }
      }} />}
      {showHelp && <HelpDialog onClose={() => setShowHelp(false)} />}
    </div>
  );
}

function ListView({ studio, onSelect, worst }: { studio: Studio; onSelect: (id: string) => void; worst: Record<string, string> }) {
  const par = parents(studio.graph);
  const names = Object.fromEntries(studio.graph.nodes.map(n => [n.id, n.name]));
  return (
    <div className="list-view">
      <table>
        <caption>Components in this design ({studio.graph.nodes.length})</caption>
        <thead><tr><th scope="col">Name</th><th scope="col">Kind</th><th scope="col">Inside</th><th scope="col">Key properties</th><th scope="col">Checks</th></tr></thead>
        <tbody>
          {parentFirstOrder(studio.graph).map(id => {
            const n = studio.graph.nodes.find(x => x.id === id)!;
            const props = ["region", "zone", "cidr"].filter(k => n.properties[k]).map(k => `${k} ${n.properties[k]}`).join(", ");
            return (
              <tr key={id} aria-selected={studio.selected === id} className={studio.selected === id ? "sel" : ""}>
                <td><button className="link" onClick={() => onSelect(id)}>{n.name}</button></td>
                <td>{studio.kinds[n.kind]?.label ?? n.kind}</td>
                <td>{par[id] ? names[par[id]] : "—"}</td>
                <td>{props || "—"}</td>
                <td><span className={`badge s-${worst[id] ?? "PASS"}`}>{worst[id] ?? "OK"}</span></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
