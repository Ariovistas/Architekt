import { useState } from "react";
import type { CatalogSummary, KindSpec } from "./model";

const ROLE_ORDER = ["owner", "network", "subnet", "route_table", "policy", "workload", "service", "external"];

export function Palette({ catalog, kinds, onAdd, selectedKind }: {
  catalog: CatalogSummary; kinds: Record<string, KindSpec>; onAdd: (kind: string) => void; selectedKind: string | null;
}) {
  const [q, setQ] = useState("");
  const providers = Object.keys(catalog.providers);
  return (
    <nav className="palette" aria-label="Resource palette">
      <input type="search" placeholder="Find a resource…" aria-label="Find a resource" value={q} onChange={e => setQ(e.target.value)} />
      <p className="hint">Click to add (inside the selected container when it fits), or drag onto the canvas.</p>
      {providers.map(p => {
        const list = Object.values(kinds).filter(k => k.provider === p)
          .filter(k => !q || `${k.label} ${k.kind} ${k.description}`.toLowerCase().includes(q.toLowerCase()))
          .sort((a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role) || a.label.localeCompare(b.label));
        if (!list.length) return null;
        return (
          <section key={p} aria-label={`${p} resources`}>
            <h3>{p === "generic" ? "Concepts" : p.toUpperCase()} <small>{catalog.providers[p].catalog_version}</small></h3>
            {list.map(k => {
              const fits = selectedKind ? k.parents.includes(selectedKind) : false;
              return (
                <button key={k.kind} className={`pal-item ${fits ? "fits" : ""}`} draggable
                  onDragStart={e => { e.dataTransfer.setData("application/x-architekt-kind", k.kind); e.dataTransfer.effectAllowed = "copy"; }}
                  onClick={() => onAdd(k.kind)} title={k.description || k.kind}>
                  <span>{k.label}</span>
                  <small>{k.exportable ? k.export : "concept"}</small>
                </button>
              );
            })}
          </section>
        );
      })}
    </nav>
  );
}
