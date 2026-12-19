import { useState } from "react";
import { api } from "./api";
import { ancestors, cidrInfo, cleanGraph, parents, type GNode, type Graph, type KindSpec, type Requirement } from "./model";
import type { Studio } from "./App";

type Say = (text: string, tone?: "" | "ok" | "warn" | "bad") => void;

export function Inspector({ studio, onChange, onDelete, say }: {
  studio: Studio; onChange: (g: Graph, note?: string) => void; onDelete: () => void; say: Say;
}) {
  const { graph, kinds, selected, selectedEdge } = studio;
  if (selectedEdge) {
    const e = graph.edges.find(x => x.id === selectedEdge);
    if (!e) return <aside className="inspector" aria-label="Inspector" />;
    const name = (id: string) => graph.nodes.find(n => n.id === id)?.name ?? id;
    const setProp = (k: string, v: unknown) => onChange({
      ...graph, edges: graph.edges.map(x => x.id === e.id ? { ...x, properties: clean({ ...x.properties, [k]: v }) } : x),
    });
    return (
      <aside className="inspector" aria-label="Inspector">
        <h2>Relation</h2>
        <p><b>{name(e.source)}</b> <span className="muted">{e.kind}</span> <b>{name(e.target)}</b></p>
        {e.kind === "traffic" && (
          <>
            <label>Protocol
              <select value={String(e.properties.protocol ?? "")} onChange={ev => setProp("protocol", ev.target.value || undefined)}>
                <option value="">(not declared)</option><option>tcp</option><option>udp</option>
              </select>
            </label>
            <label>Port <input inputMode="numeric" value={String(e.properties.port ?? "")}
              onChange={ev => setProp("port", ev.target.value ? Number(ev.target.value) : undefined)} /></label>
            <label className="check"><input type="checkbox" checked={e.properties.reviewed === true}
              onChange={ev => setProp("reviewed", ev.target.checked || undefined)} /> Boundary reviewed</label>
            <p className="hint">Internet traffic should enter through a load balancer, or be marked reviewed (rule SEC-007).</p>
          </>
        )}
        <button className="danger" onClick={onDelete}>Remove relation</button>
      </aside>
    );
  }
  const n = graph.nodes.find(x => x.id === selected);
  if (!n) {
    return (
      <aside className="inspector" aria-label="Inspector">
        <h2>Design</h2>
        <dl className="facts">
          <dt>Components</dt><dd>{graph.nodes.length}</dd>
          <dt>Relations</dt><dd>{graph.edges.length}</dd>
          <dt>Redundancy rules</dt><dd>{graph.requirements.length}</dd>
          <dt>Accepted risks</dt><dd>{graph.suppressions?.length ?? 0}</dd>
          {studio.head && <><dt>Revision</dt><dd>#{studio.head.seq}</dd><dt>Design hash</dt><dd className="mono">{studio.head.semantic_hash.slice(0, 16)}…</dd></>}
        </dl>
        <p className="hint">Select a component to edit it. Nothing here talks to a cloud account.</p>
      </aside>
    );
  }
  const spec = kinds[n.kind];
  return (
    <aside className="inspector" aria-label="Inspector">
      <h2>{spec?.label ?? n.kind}</h2>
      {spec?.description && <p className="hint">{spec.description}{spec.reference && <> <a href={spec.reference} target="_blank" rel="noreferrer noopener">Docs</a></>}</p>}
      <NodeEditor key={n.id} node={n} spec={spec} studio={studio} onChange={onChange} say={say} />
      <Requirements node={n} studio={studio} onChange={onChange} />
      <button className="danger" onClick={onDelete}>Remove {n.name}</button>
    </aside>
  );
}

function clean<T extends Record<string, unknown>>(o: T): T {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== "")) as T;
}

function regionsFor(studio: Studio, provider: string): Record<string, string[]> {
  if (provider === "generic") {
    const all: Record<string, string[]> = {};
    for (const p of Object.values(studio.catalog.providers)) Object.assign(all, p.regions);
    return all;
  }
  return studio.catalog.providers[provider]?.regions ?? {};
}

function NodeEditor({ node, spec, studio, onChange, say }: {
  node: GNode; spec?: KindSpec; studio: Studio; onChange: (g: Graph, note?: string) => void; say: Say;
}) {
  const { graph } = studio;
  const update = (patch: Partial<GNode>) => onChange({ ...graph, nodes: graph.nodes.map(x => x.id === node.id ? { ...x, ...patch } : x) });
  const setProp = (k: string, v: unknown) => update({ properties: clean({ ...node.properties, [k]: v }) });
  const regions = spec ? regionsFor(studio, spec.provider) : {};
  // The region that applies to this node: its own, or the nearest ancestor's.
  const inheritedRegion = [node.id, ...ancestors(graph, node.id)]
    .map(id => graph.nodes.find(x => x.id === id)?.properties.region).find(Boolean) as string | undefined;
  const zones = inheritedRegion && regions[inheritedRegion] ? regions[inheritedRegion] : Object.values(regions).flat();
  const parentId = parents(graph)[node.id];

  const suggest = async (prop: string) => {
    if (!parentId) { say("Put this inside a network first so a free range can be suggested.", "warn"); return; }
    try {
      const r = await api("POST", "/v1/netplan/suggest", { graph: cleanGraph(graph), container_id: parentId, prefix_length: 24 });
      if (r.next) { setProp(prop, r.next); say(`Suggested ${r.next}, the first free /24 in ${r.outer}.`, "ok"); }
      else say(`No free /24 left in ${r.outer}. Free blocks: ${r.free.join(", ") || "none"}.`, "bad");
    } catch (e: any) { say(e.message, "bad"); }
  };

  return (
    <div className="editor">
      <label>Name <input value={node.name} maxLength={63} onChange={e => update({ name: e.target.value })} /></label>
      {spec && Object.entries(spec.properties).map(([k, p]) => {
        const v = node.properties[k];
        const id = `prop-${k}`;
        const req = p.required ? " *" : "";
        if (p.type === "region") {
          return <label key={k} htmlFor={id}>{k}{req}
            <select id={id} value={String(v ?? "")} onChange={e => setProp(k, e.target.value || undefined)}>
              <option value="">(choose)</option>
              {Object.keys(regions).map(r => <option key={r}>{r}</option>)}
            </select></label>;
        }
        if (p.type === "zone") {
          return <label key={k} htmlFor={id}>{k}{req}
            <select id={id} value={String(v ?? "")} onChange={e => setProp(k, e.target.value || undefined)}>
              <option value="">(choose)</option>
              {zones.map(z => <option key={z}>{z}</option>)}
            </select></label>;
        }
        if (p.type === "domain") {
          const all = Object.entries(regions).flatMap(([r, zs]) => [r, ...zs]);
          return <label key={k} htmlFor={id}>{k}{req}
            <input id={id} list={`${id}-list`} value={String(v ?? "")} onChange={e => setProp(k, e.target.value || undefined)} />
            <datalist id={`${id}-list`}>{all.map(d => <option key={d} value={d} />)}</datalist></label>;
        }
        if (p.type === "cidr") {
          const text = String(v ?? "");
          return <div key={k} className="field">
            <label htmlFor={id}>{k}{req}</label>
            <div className="row">
              <input id={id} className="mono" value={text} placeholder="10.0.1.0/24" onChange={e => setProp(k, e.target.value || undefined)} />
              {spec.address === "range" && <button type="button" onClick={() => suggest(k)} title="Suggest the next free /24">Suggest</button>}
            </div>
            {text && <small className="hint">{cidrInfo(text, spec.reserved_addresses)}{spec.prefix_limits ? `; allowed /${spec.prefix_limits[0]}–/${spec.prefix_limits[1]}` : ""}</small>}
          </div>;
        }
        if (p.type === "number") {
          return <label key={k} htmlFor={id}>{k}{req}
            <input id={id} inputMode="decimal" value={v === undefined ? "" : String(v)}
              onChange={e => setProp(k, e.target.value === "" ? undefined : Number(e.target.value))} /></label>;
        }
        if (p.type === "ingress_rules") {
          return <Ingress key={k} rules={(v as any[]) ?? []} onChange={rules => setProp(k, rules)} />;
        }
        return <label key={k} htmlFor={id}>{k}{req}
          <input id={id} value={String(v ?? "")} onChange={e => setProp(k, e.target.value || undefined)} /></label>;
      })}
      {!spec && <p className="bad">This kind is not in the pinned catalog, so it cannot be edited or exported.</p>}
    </div>
  );
}

function Ingress({ rules, onChange }: { rules: any[]; onChange: (r: any[]) => void }) {
  const set = (i: number, k: string, v: unknown) => onChange(rules.map((r, j) => j === i ? clean({ ...r, [k]: v }) : r));
  return (
    <fieldset className="ingress">
      <legend>Ingress rules</legend>
      {rules.map((r, i) => (
        <div key={i} className="ingress-row">
          <input aria-label={`Rule ${i + 1} source`} className="mono" value={r.source ?? ""} placeholder="10.0.0.0/16" onChange={e => set(i, "source", e.target.value)} />
          <select aria-label={`Rule ${i + 1} protocol`} value={r.protocol ?? "tcp"} onChange={e => set(i, "protocol", e.target.value)}>
            <option>tcp</option><option>udp</option><option>icmp</option><option>all</option>
          </select>
          <input aria-label={`Rule ${i + 1} port`} value={r.port ?? ""} placeholder="443" disabled={r.protocol === "icmp" || r.protocol === "all"}
            onChange={e => set(i, "port", /^\d+$/.test(e.target.value) ? Number(e.target.value) : e.target.value || undefined)} />
          <input aria-label={`Rule ${i + 1} description`} value={r.description ?? ""} placeholder="why this is open" maxLength={120} onChange={e => set(i, "description", e.target.value)} />
          <button type="button" aria-label={`Remove rule ${i + 1}`} onClick={() => onChange(rules.filter((_, j) => j !== i))}>×</button>
        </div>
      ))}
      <button type="button" onClick={() => onChange([...rules, { source: "10.0.0.0/16", protocol: "tcp", port: 443, description: "" }])}>Add rule</button>
    </fieldset>
  );
}

function Requirements({ node, studio, onChange }: { node: GNode; studio: Studio; onChange: (g: Graph, note?: string) => void }) {
  const { graph } = studio;
  const mine = graph.requirements.filter(r => r.node === node.id);
  const [adding, setAdding] = useState(false);
  const others = graph.nodes.filter(n => n.id !== node.id && ["workload", "service"].includes(studio.kinds[n.kind]?.role ?? ""));
  const setReq = (id: string, patch: Partial<Requirement>) =>
    onChange({ ...graph, requirements: graph.requirements.map(r => r.id === id ? clean({ ...r, ...patch }) as Requirement : r) });
  if (!["workload", "service"].includes(studio.kinds[node.kind]?.role ?? "")) return null;
  return (
    <fieldset className="reqs">
      <legend>Needs (k of n)</legend>
      {mine.length === 0 && <p className="hint">No dependencies declared. Add one so failure scenarios can follow it.</p>}
      {mine.map(r => (
        <div key={r.id} className="req">
          <div className="row">
            <label>needs <input aria-label="k" type="number" min={1} max={r.members.length} value={r.k}
              onChange={e => setReq(r.id, { k: Math.max(1, Math.min(r.members.length, Number(e.target.value))) })} /></label>
            <span>of {r.members.length}</span>
            <button type="button" aria-label="Remove requirement" onClick={() => onChange({ ...graph, requirements: graph.requirements.filter(x => x.id !== r.id) })}>×</button>
          </div>
          <div className="chips">
            {others.map(o => (
              <label key={o.id} className="chip">
                <input type="checkbox" checked={r.members.includes(o.id)} onChange={e => {
                  const members = e.target.checked ? [...r.members, o.id] : r.members.filter(m => m !== o.id);
                  if (members.length) setReq(r.id, { members, k: Math.min(r.k, members.length) });
                }} /> {o.name}
              </label>
            ))}
          </div>
          <div className="row">
            <label>capacity needed <input inputMode="decimal" value={r.capacity_needed ?? ""}
              onChange={e => setReq(r.id, { capacity_needed: e.target.value === "" ? undefined : Number(e.target.value), routing: e.target.value === "" ? undefined : "load_balanced" })} /></label>
          </div>
        </div>
      ))}
      {adding ? (
        <div className="chips">
          {others.map(o => <button key={o.id} type="button" onClick={() => {
            onChange({ ...graph, requirements: [...graph.requirements, { id: crypto.randomUUID(), node: node.id, members: [o.id], k: 1 }] },
              `${node.name} now needs ${o.name}. Unsaved.`);
            setAdding(false);
          }}>{o.name}</button>)}
          <button type="button" onClick={() => setAdding(false)}>Cancel</button>
        </div>
      ) : <button type="button" onClick={() => setAdding(true)} disabled={!others.length}>Add dependency</button>}
    </fieldset>
  );
}
