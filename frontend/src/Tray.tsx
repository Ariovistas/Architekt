import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { exampleAssumptions, filterFindings, suppressionFor, type Finding, type FindingFilter, type Graph } from "./model";
import type { Studio } from "./App";

export type TrayTab = "diagnostics" | "rules" | "scenarios" | "sweep" | "cost" | "export" | "revisions";
const TABS: [TrayTab, string][] = [
  ["diagnostics", "Diagnostics"], ["rules", "Rules"], ["scenarios", "Failures"], ["sweep", "Sweep"],
  ["cost", "Cost"], ["export", "Export"], ["revisions", "Revisions"],
];

type Say = (text: string, tone?: "" | "ok" | "warn" | "bad") => void;
interface TrayProps {
  studio: Studio; tab: TrayTab; setTab: (t: TrayTab) => void; validationIsDraft: boolean;
  focusNodes: (ids: string[]) => void; onGraphChange: (g: Graph, note?: string) => void;
  reload: () => void; say: Say; fail: (e: unknown) => void;
}

export function Tray(props: TrayProps) {
  const { studio, tab, setTab } = props;
  const s = studio.validation?.summary;
  const count = (t: TrayTab) => t === "diagnostics" && s ? ` (${s.findings - (s.suppressed ?? 0)})` : "";
  return (
    <section className="tray" aria-label="Analysis">
      <div className="tabs" role="tablist">
        {TABS.map(([id, label]) => (
          <button key={id} role="tab" id={`tab-${id}`} aria-selected={tab === id} aria-controls="tray-panel"
            className={tab === id ? "active" : ""} onClick={() => setTab(id)}>{label}{count(id)}</button>
        ))}
        {studio.dirty && <span className="pill warn" title="Saved analyses use the last saved revision">unsaved changes</span>}
      </div>
      <div className="tray-body" id="tray-panel" role="tabpanel" aria-labelledby={`tab-${tab}`}>
        {tab === "diagnostics" && <Diagnostics {...props} />}
        {tab === "rules" && <Rules {...props} />}
        {tab === "scenarios" && <Scenarios {...props} />}
        {tab === "sweep" && <Sweep {...props} />}
        {tab === "cost" && <Cost {...props} />}
        {tab === "export" && <Export {...props} />}
        {tab === "revisions" && <Revisions {...props} />}
      </div>
    </section>
  );
}

const needsSave = <p className="hint">Save a revision first. Analyses run on saved revisions so their results can be traced.</p>;
const nodeNames = (g: Graph) => Object.fromEntries(g.nodes.map(n => [n.id, n.name]));

// ---- diagnostics ---------------------------------------------------------------------------
function Diagnostics({ studio, validationIsDraft, focusNodes, onGraphChange, say }: TrayProps) {
  const [filter, setFilter] = useState<FindingFilter>({ severity: "all", status: "all", text: "", showAccepted: true });
  const [accepting, setAccepting] = useState<Finding | null>(null);
  const v = studio.validation;
  const names = useMemo(() => nodeNames(studio.graph), [studio.graph]);
  if (!v) return <p className="hint">Checking the design…</p>;
  const list = filterFindings(v.findings, filter, names);
  const s = v.summary;
  return (
    <div className="diag">
      <div className="summary-row">
        <span className={`pill ${s.blockers ? "bad" : "ok"}`}>{s.blockers} blocking</span>
        <span className="pill warn">{s.warnings} warnings</span>
        <span className="pill">{s.unknown ?? 0} unknown</span>
        <span className="pill accepted">{s.suppressed ?? 0} accepted</span>
        <span className="muted">{validationIsDraft ? "Live check of unsaved changes" : "Saved revision"} · engine {v.engine_version} · {Math.round(v.duration_ms)} ms</span>
        <span className="grow" />
        <label className="sr-only" htmlFor="f-sev">Severity</label>
        <select id="f-sev" value={filter.severity} onChange={e => setFilter({ ...filter, severity: e.target.value })}>
          <option value="all">All severities</option><option value="blocker">Blockers</option><option value="warning">Warnings</option><option value="info">Info</option>
        </select>
        <label className="sr-only" htmlFor="f-status">Status</label>
        <select id="f-status" value={filter.status} onChange={e => setFilter({ ...filter, status: e.target.value })}>
          <option value="all">All statuses</option><option>FAIL</option><option>UNKNOWN</option><option>ERROR</option><option>ACCEPTED</option>
        </select>
        <input aria-label="Filter findings" placeholder="Filter by rule, text or component" value={filter.text}
          onChange={e => setFilter({ ...filter, text: e.target.value })} />
        <label className="check"><input type="checkbox" checked={filter.showAccepted}
          onChange={e => setFilter({ ...filter, showAccepted: e.target.checked })} /> accepted</label>
      </div>
      {list.length === 0 ? (
        <p className="empty">{v.findings.length ? "No findings match the filter." : "No findings. Every applicable rule passed."}</p>
      ) : (
        <ul className="findings">
          {list.map((f, i) => (
            <li key={`${f.rule}-${i}`} className={`finding ${f.suppressed ? "accepted" : f.status.toLowerCase()}`}>
              <button className="finding-main" onClick={() => focusNodes(f.nodes)} title="Show on the canvas">
                <span className="rule">{f.rule}</span>
                <span className={`status ${f.suppressed ? "accepted" : f.status.toLowerCase()}`}>{f.suppressed ? "ACCEPTED" : f.status}</span>
                {f.blocks_export && !f.suppressed && <span className="pill bad">blocks export</span>}
                <span className="msg">{f.message}</span>
              </button>
              {f.remediation && <div className="fix">{f.remediation}</div>}
              {f.suppressed
                ? <div className="fix">Accepted until {f.suppressed.expires}: {f.suppressed.reason}</div>
                : f.status === "FAIL" && <button className="small" onClick={() => setAccepting(f)}>Accept risk…</button>}
            </li>
          ))}
        </ul>
      )}
      {accepting && <AcceptRisk finding={accepting} onCancel={() => setAccepting(null)} onAccept={(reason, expires) => {
        const sup = suppressionFor(accepting, reason, expires, crypto.randomUUID());
        onGraphChange({ ...studio.graph, suppressions: [...(studio.graph.suppressions ?? []), sup] },
          `Accepted ${accepting.rule} until ${expires}. Save to keep it.`);
        setAccepting(null);
        say(`Accepted ${accepting.rule} until ${expires}. Save to keep it.`, "ok");
      }} />}
    </div>
  );
}

function AcceptRisk({ finding, onCancel, onAccept }: { finding: Finding; onCancel: () => void; onAccept: (reason: string, expires: string) => void }) {
  const inNinety = new Date(Date.now() + 90 * 864e5).toISOString().slice(0, 10);
  const [reason, setReason] = useState("");
  const [expires, setExpires] = useState(inNinety);
  return (
    <form className="accept" onSubmit={e => { e.preventDefault(); if (reason.trim().length >= 8) onAccept(reason.trim(), expires); }}>
      <p>Accept <b>{finding.rule}</b>? It stays visible as ACCEPTED and comes back when it expires. Blocking rules still block export.</p>
      <label>Reason (who decided and why) <input value={reason} minLength={8} maxLength={300} required onChange={e => setReason(e.target.value)} /></label>
      <label>Expires <input type="date" value={expires} onChange={e => setExpires(e.target.value)} required /></label>
      <div className="row"><button className="primary" type="submit" disabled={reason.trim().length < 8}>Accept risk</button><button type="button" onClick={onCancel}>Cancel</button></div>
    </form>
  );
}

// ---- rules ---------------------------------------------------------------------------------
function Rules({ studio, fail }: TrayProps) {
  const [rules, setRules] = useState<any[] | null>(null);
  useEffect(() => { api("GET", "/v1/rules").then(r => setRules(r.rules), fail); }, []);
  const status: Record<string, any> = Object.fromEntries((studio.validation?.rules ?? []).map((r: any) => [r.rule ?? r.id, r]));
  if (!rules) return <p className="hint">Loading rules…</p>;
  return (
    <table className="grid">
      <thead><tr><th>Rule</th><th>Checks</th><th>Severity</th><th>Blocks export</th><th>This design</th></tr></thead>
      <tbody>{rules.map(r => {
        const st = status[r.id];
        return <tr key={r.id}>
          <td className="mono">{r.id}</td>
          <td><b>{r.title}</b><div className="muted">{r.why}</div></td>
          <td>{r.severity}</td><td>{r.blocks_export ? "yes" : "no"}</td>
          <td>{st ? <span className={`status ${String(st.status).toLowerCase()}`}>{st.status}</span> : "—"}</td>
        </tr>;
      })}</tbody>
    </table>
  );
}

// ---- failure scenarios ---------------------------------------------------------------------
function Scenarios({ studio, focusNodes, fail }: TrayProps) {
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const head = studio.head;
  useEffect(() => setRes(null), [head?.id]);
  if (!head) return needsSave;
  const run = async () => {
    setBusy(true);
    try { setRes((await api("POST", `/v1/revisions/${head.id}/analyses`, { kind: "scenarios" })).result); } catch (e) { fail(e); }
    setBusy(false);
  };
  return (
    <div>
      <div className="summary-row">
        <button className="primary" onClick={run} disabled={busy}>{busy ? "Running…" : `Run failure scenarios on #${head.seq}`}</button>
        <span className="muted">Each scenario removes zones, regions or components and follows the declared dependencies.</span>
      </div>
      {res && (res.results.length === 0
        ? <p className="empty">This design has no scenarios. Add some in the design file or try the Sweep tab, which makes them for you.</p>
        : <div className="cards">{res.results.map((r: any) => (
          <article key={r.scenario.id} className="card">
            <h3>{r.scenario.name}</h3>
            <p className="muted">{r.counts.DOWN ?? 0} down · {r.counts.DEGRADED ?? 0} degraded · {r.counts.UNKNOWN ?? 0} unknown</p>
            <ul>{r.affected.map((a: any) => (
              <li key={a.node}>
                <button className="link" onClick={() => focusNodes([a.node, ...a.root_causes.map((c: any) => c.node)])}>
                  <span className={`status ${a.state.toLowerCase()}`}>{a.state}</span> {a.name}
                </button>
                <div className="muted">{a.reason}{a.root_causes.length ? ` · root cause: ${a.root_causes.map((c: any) => c.name).join(", ")}` : ""}</div>
              </li>
            ))}</ul>
            {r.affected.length === 0 && <p className="ok-text">Nothing goes down.</p>}
          </article>
        ))}</div>)}
    </div>
  );
}

// ---- sweep ---------------------------------------------------------------------------------
function Sweep({ studio, focusNodes, fail }: TrayProps) {
  const [res, setRes] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const head = studio.head;
  useEffect(() => setRes(null), [head?.id]);
  if (!head) return needsSave;
  const run = async () => {
    setBusy(true);
    try { setRes((await api("POST", `/v1/revisions/${head.id}/sweep`)).result); } catch (e) { fail(e); }
    setBusy(false);
  };
  const spofs = res?.single_points_of_failure ?? [];
  return (
    <div>
      <div className="summary-row">
        <button className="primary" onClick={run} disabled={busy}>{busy ? "Sweeping…" : `Sweep single failures on #${head.seq}`}</button>
        <span className="muted">Removes every zone, region and component one at a time.</span>
      </div>
      {res && <>
        <div className="summary-row">
          <span className={`pill ${spofs.length ? "bad" : "ok"}`}>{spofs.length} single points of failure</span>
          <span className="pill warn">{res.domain_risks.length} risky zones or regions</span>
          <span className="muted">{res.cases.length} cases checked</span>
        </div>
        {spofs.length > 0 && <>
          <h3>Single points of failure</h3>
          <ul className="findings">{spofs.map((s: any) => (
            <li key={s.node} className="finding fail">
              <button className="finding-main" onClick={() => focusNodes([s.node])}>
                <span className="rule">{s.name}</span><span className="msg">takes down {s.takes_down.join(", ")}</span>
              </button>
            </li>
          ))}</ul>
        </>}
        {res.domain_risks.length > 0 && <>
          <h3>Zones and regions that take others with them</h3>
          <ul className="findings">{res.domain_risks.map((d: any) => (
            <li key={`${d.kind}-${d.target}`} className="finding unknown"><div className="finding-main">
              <span className="rule">{d.kind} {d.target}</span><span className="msg">also takes down {d.takes_down.join(", ")}</span>
            </div></li>
          ))}</ul>
        </>}
        {spofs.length === 0 && res.domain_risks.length === 0 && <p className="empty">No single failure takes down a dependent service.</p>}
        <p className="hint">{res.note}</p>
      </>}
    </div>
  );
}

// ---- cost ----------------------------------------------------------------------------------
function Cost({ studio, fail, say }: TrayProps) {
  const head = studio.head;
  const [text, setText] = useState("");
  const [res, setRes] = useState<any>(null);
  const [cmp, setCmp] = useState<any>(null);
  const [revs, setRevs] = useState<any[]>([]);
  const [other, setOther] = useState("");
  useEffect(() => {
    setText(JSON.stringify(exampleAssumptions(studio.graph, studio.kinds), null, 2));
    setRes(null); setCmp(null);
    if (studio.project) api("GET", `/v1/projects/${studio.project.id}/revisions`).then(r => setRevs(r.revisions), fail);
  }, [head?.id]);
  if (!head) return needsSave;
  const parsed = () => { try { return JSON.parse(text); } catch { say("The usage assumptions are not valid JSON.", "bad"); return null; } };
  const estimate = async () => {
    const a = parsed(); if (!a) return;
    try { setRes((await api("POST", `/v1/revisions/${head.id}/analyses`, { kind: "cost", assumptions: a })).result); setCmp(null); } catch (e) { fail(e); }
  };
  const compare = async () => {
    const a = parsed(); if (!a || !other) return;
    try { setCmp(await api("POST", "/v1/cost/compare", { a: other, b: head.id, assumptions: a })); } catch (e) { fail(e); }
  };
  return (
    <div className="cost">
      <div className="cost-input">
        <label htmlFor="assumptions">Usage assumptions (JSON)</label>
        <textarea id="assumptions" className="mono" spellCheck={false} value={text} onChange={e => setText(e.target.value)} />
        <div className="row">
          <button className="primary" onClick={estimate}>Estimate #{head.seq}</button>
          <select aria-label="Compare with revision" value={other} onChange={e => setOther(e.target.value)}>
            <option value="">Compare with…</option>
            {revs.filter(r => r.id !== head.id).map(r => <option key={r.id} value={r.id}>#{r.seq} {r.message}</option>)}
          </select>
          <button onClick={compare} disabled={!other}>Compare</button>
        </div>
      </div>
      <div className="cost-out">
        {res && <>
          <div className="summary-row">
            <span className="big">{res.currency} {res.known_subtotal}</span>
            <span className={`pill ${res.complete ? "ok" : "warn"}`}>{res.complete ? "complete" : `incomplete: ${res.missing_lines.length} line(s) unpriced`}</span>
            {res.rate_card_age?.stale && <span className="pill warn">{res.rate_card_age.note}</span>}
          </div>
          <table className="grid"><thead><tr><th>Line</th><th>Quantity</th><th>Rate</th><th>Amount</th></tr></thead>
            <tbody>{res.lines.map((l: any) => <tr key={l.key} className={l.status !== "PRICED" ? "warn-row" : ""}>
              <td>{l.key}</td><td>{l.count} × {l.quantity} {l.unit}</td><td>{l.status === "PRICED" ? `${l.rate}/${l.rate_unit}` : l.status}</td><td className="num">{l.amount ?? "—"}</td>
            </tr>)}</tbody></table>
          <p className="hint">{res.note}</p>
        </>}
        {cmp && <>
          <div className="summary-row"><span className="big">Δ {cmp.currency} {cmp.aligned_delta}</span>
            <span className={`pill ${cmp.conclusive ? "ok" : "warn"}`}>{cmp.conclusive ? "conclusive" : "not conclusive"}</span></div>
          <table className="grid"><thead><tr><th>Line</th><th>Before</th><th>Now</th><th>Change</th></tr></thead>
            <tbody>{cmp.aligned.map((l: any) => <tr key={l.key}><td>{l.key}</td><td className="num">{l.a}</td><td className="num">{l.b}</td><td className="num">{l.delta}</td></tr>)}
              {cmp.unaligned.map((l: any) => <tr key={l.key} className="warn-row"><td>{l.key}</td><td>{l.a}</td><td>{l.b}</td><td>—</td></tr>)}</tbody></table>
          <p className="hint">{cmp.note}</p>
        </>}
        {!res && !cmp && <p className="hint">Rates are illustrative sample values, not real provider prices. An estimate is never a bill.</p>}
      </div>
    </div>
  );
}

// ---- export and jobs -----------------------------------------------------------------------
function Export({ studio, fail, say }: TrayProps) {
  const head = studio.head;
  const [jobs, setJobs] = useState<any[]>([]);
  const refresh = () => api("GET", "/v1/jobs?limit=20").then(r => setJobs(r.jobs), fail);
  useEffect(() => { refresh(); }, [head?.id]);
  const active = jobs.some(j => j.state === "queued" || j.state === "running");
  useEffect(() => {
    if (!active) return;
    const t = setInterval(refresh, 700);
    return () => clearInterval(t);
  }, [active]);
  if (!head) return needsSave;
  const exp = studio.validation?.export;
  const submit = async (kind: string) => {
    try {
      const j = await api("POST", "/v1/jobs", { kind, revision_id: head.id });
      say(j.created ? `Started ${kind} for revision #${head.seq}.` : `That ${kind} already exists for this exact revision.`, "ok");
      refresh();
    } catch (e) { fail(e); }
  };
  const mine = jobs.filter(j => j.params?.revision_id === head.id);
  return (
    <div className="export">
      <div className="summary-row">
        <button className="primary" onClick={() => submit("export")} disabled={studio.dirty || !exp?.eligible}
          title={exp?.eligible ? "Write OpenTofu JSON for this revision" : (exp?.reasons ?? []).join("; ")}>Export OpenTofu JSON</button>
        <button onClick={() => submit("bundle")} disabled={studio.dirty}>Report bundle (.zip)</button>
        <button onClick={() => submit("sweep")} disabled={studio.dirty}>Sweep in background</button>
        <span className="grow" />
        <a href={`/v1/revisions/${head.id}/report`} target="_blank" rel="noreferrer">HTML report</a>
        <a href={`/v1/revisions/${head.id}/report.md`} target="_blank" rel="noreferrer">Markdown</a>
        <a href={`/v1/revisions/${head.id}/diagram.svg`} target="_blank" rel="noreferrer">Diagram</a>
        <a href={`/v1/revisions/${head.id}/design`}>Design file</a>
      </div>
      {exp && !exp.eligible && <p className="hint">Export is off for this revision: {(exp.reasons ?? []).join("; ") || "fix the blocking findings first"}.</p>}
      {studio.dirty && <p className="hint">Save first. Exports are tied to a saved revision and its exact design hash.</p>}
      <table className="grid">
        <thead><tr><th>Job</th><th>State</th><th>Progress</th><th>Result</th><th /></tr></thead>
        <tbody>{mine.length === 0 ? <tr><td colSpan={5} className="muted">No jobs for revision #{head.seq} yet.</td></tr> :
          mine.map(j => <tr key={j.id}>
            <td>{j.kind}<div className="muted mono">{j.id.slice(0, 8)}</div></td>
            <td><span className={`status ${j.state}`}>{j.state}</span>{j.attempt > 1 && <span className="muted"> try {j.attempt}</span>}</td>
            <td><progress max={100} value={j.progress} aria-label={`${j.kind} progress`} /> <span className="muted">{j.message}</span></td>
            <td>{jobResult(j)}</td>
            <td>{(j.state === "queued" || j.state === "running") && <button className="small" onClick={async () => { try { await api("POST", `/v1/jobs/${j.id}/cancel`); refresh(); } catch (e) { fail(e); } }}>Cancel</button>}</td>
          </tr>)}</tbody>
      </table>
    </div>
  );
}

function jobResult(j: any) {
  if (j.state === "failed") return <span className="bad">{j.error_class}: {j.error_message}</span>;
  const r = j.result;
  if (j.state !== "succeeded" || !r) return null;
  if (j.kind === "export") return <><a href={`/v1/artifacts/${r.artifact_id}/download`}>Download zip</a> <span className="muted mono">{r.sha256.slice(0, 12)}</span>{r.validation?.structure?.status && <span className="pill ok">{r.validation.structure.status}</span>}</>;
  if (j.kind === "bundle") return <><a href={`/v1/bundles/${r.bundle_sha256}`}>Download bundle</a> <span className="muted">{(r.bytes / 1024).toFixed(1)} KiB</span></>;
  if (j.kind === "sweep") return <span>{r.single_points_of_failure} single points of failure</span>;
  return <span className="muted">done</span>;
}

// ---- revisions -----------------------------------------------------------------------------
function Revisions({ studio, reload, fail, say }: TrayProps) {
  const [revs, setRevs] = useState<any[]>([]);
  const [diff, setDiff] = useState<any>(null);
  const [notes, setNotes] = useState<any[]>([]);
  const [note, setNote] = useState("");
  const pid = studio.project?.id;
  const head = studio.head;
  useEffect(() => {
    if (!pid) return;
    api("GET", `/v1/projects/${pid}/revisions`).then(r => setRevs(r.revisions), fail);
    if (head) api("GET", `/v1/revisions/${head.id}/notes`).then(r => setNotes(r.notes), fail);
    setDiff(null);
  }, [pid, head?.id]);
  if (!pid || !head) return needsSave;
  const showDiff = async (rid: string) => { try { setDiff(await api("GET", `/v1/revisions/${head.id}/diff?against=${rid}`)); } catch (e) { fail(e); } };
  const restore = async (rid: string, seq: number) => {
    if (studio.dirty && !confirm("Restoring replaces your unsaved changes. Continue?")) return;
    try { await api("POST", `/v1/projects/${pid}/restore`, { revision_id: rid, expected_head: head.id }); say(`Restored revision #${seq} as a new revision.`, "ok"); reload(); } catch (e) { fail(e); }
  };
  const addNote = async () => {
    try { await api("POST", `/v1/revisions/${head.id}/notes`, { note }); setNote(""); setNotes((await api("GET", `/v1/revisions/${head.id}/notes`)).notes); } catch (e) { fail(e); }
  };
  return (
    <div className="revs">
      <table className="grid">
        <thead><tr><th>#</th><th>Message</th><th>Saved</th><th>Design hash</th><th /></tr></thead>
        <tbody>{[...revs].reverse().map(r => <tr key={r.id} className={r.id === head.id ? "current" : ""}>
          <td>{r.seq}</td><td>{r.message}</td><td>{new Date(r.created_at).toLocaleString()}</td><td className="mono">{r.semantic_hash.slice(0, 12)}</td>
          <td>{r.id !== head.id && <><button className="small" onClick={() => showDiff(r.id)}>Diff</button> <button className="small" onClick={() => restore(r.id, r.seq)}>Restore</button></>}</td>
        </tr>)}</tbody>
      </table>
      {diff && <DiffView diff={diff} />}
      <div className="notes">
        <h3>Notes on #{head.seq}</h3>
        <ul>{notes.map(n => <li key={n.id}>{n.created_at && <span className="muted">{new Date(n.created_at).toLocaleString()} </span>}{n.note}</li>)}</ul>
        <div className="row"><input aria-label="New note" value={note} maxLength={2000} placeholder="Decision, reviewer, ticket…" onChange={e => setNote(e.target.value)} />
          <button onClick={addNote} disabled={!note.trim()}>Add note</button></div>
      </div>
    </div>
  );
}

function DiffView({ diff }: { diff: any }) {
  if (diff.semantic_empty) return <p className="empty">Same design{diff.layout.equal ? "" : "; only positions moved"}.</p>;
  const sections = ["nodes", "edges", "requirements", "scenarios"] as const;
  return (
    <div className="diffview">
      {sections.map(k => {
        const d = diff.semantic[k];
        if (!d || (!d.added.length && !d.removed.length && !d.changed.length)) return null;
        return <div key={k}><h4>{k}</h4><ul>
          {d.added.map((x: any) => <li key={`a${x.id}`} className="add">+ {x.label ?? x.id}</li>)}
          {d.removed.map((x: any) => <li key={`r${x.id}`} className="del">− {x.label ?? x.id}</li>)}
          {d.changed.map((x: any) => <li key={`c${x.id}`} className="chg">~ {x.label ?? x.id}: {x.changes.map((c: any) => `${c.field} ${JSON.stringify(c.before)} → ${JSON.stringify(c.after)}`).join("; ")}</li>)}
        </ul></div>;
      })}
      {diff.catalog_drift && <p className="hint">These revisions use different catalog versions.</p>}
    </div>
  );
}
