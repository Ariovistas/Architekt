"""Static HTML design report with an SVG diagram.

Everything user-provided is HTML-escaped. The SVG uses only rectangles, lines and text drawn by this
module; no scripts, no external URLs, no embedded user markup.
"""

from __future__ import annotations

from html import escape

from .catalog import Catalog
from .graph import Graph
from .layout import HEADER, NODE_H, NODE_W, PAD, auto_layout

STATUS_COLOR = {"PASS": "#1f7a6d", "FAIL": "#b3261e", "UNKNOWN": "#a86b00", "NOT_APPLICABLE": "#666", "ERROR": "#b3261e",
                "ACCEPTED": "#4a6fa5"}
ROLE_FILL = {"network": "#e6f2ef", "subnet": "#f3f7f6", "policy": "#fff4e0", "route_table": "#eef0f7",
             "owner": "#f1eef7", "workload": "#f7f2ea", "service": "#f7f2ea",
             "external": "#eef3fb"}


def _placement(graph: Graph, layout: dict) -> tuple[dict, dict]:
    """Positions from the stored layout, falling back to auto-layout for nodes without one."""
    auto = auto_layout(graph)
    pos = dict(auto["positions"])
    if all(n in layout.get("positions", {}) for n in graph.nodes):
        pos = {n: layout["positions"][n] for n in graph.nodes}
    placed = {n: (int(p["x"]), int(p["y"])) for n, p in pos.items()}
    boxes: dict[str, tuple[int, int, int, int]] = {}

    def bounds(nid: str) -> tuple[int, int, int, int]:
        x, y = placed[nid]
        x2, y2 = x + NODE_W, y + NODE_H
        for c in graph.children.get(nid, ()):
            cx1, cy1, cx2, cy2 = bounds(c)
            x, y, x2, y2 = min(x, cx1 - PAD), min(y, cy1 - HEADER), max(x2, cx2 + PAD), max(y2, cy2 + PAD)
        boxes[nid] = (x, y, x2, y2)
        return boxes[nid]

    for n in graph.nodes:
        if graph.parent.get(n) is None:
            bounds(n)
    return placed, boxes


def _depth(graph: Graph, nid: str) -> int:
    d, cur = 0, graph.parent.get(nid)
    while cur is not None:
        d, cur = d + 1, graph.parent.get(cur)
    return d


def render_svg(graph: Graph, catalog: Catalog, layout: dict, statuses: dict[str, str] | None = None) -> str:
    """Standalone SVG: containers as boxes, leaves as cards, relation edges as lines.

    ``statuses`` (node id to worst finding status) adds a coloured marker to each card.
    """
    if not graph.nodes:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="60"><text x="10" y="30">Empty design</text></svg>'
    placed, boxes = _placement(graph, layout)
    min_x = min(b[0] for b in boxes.values()) - 20
    min_y = min(b[1] for b in boxes.values()) - 20
    max_x = max(b[2] for b in boxes.values()) + 20
    max_y = max(b[3] for b in boxes.values()) + 20
    width, height = max_x - min_x, max_y - min_y
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{min_x} {min_y} {width} {height}" '
             f'width="{width}" height="{height}" font-family="system-ui, sans-serif" font-size="12">',
             f'<rect x="{min_x}" y="{min_y}" width="{width}" height="{height}" fill="#fbfaf6"/>']
    order = sorted(graph.nodes, key=lambda n: (_depth(graph, n), n))
    for nid in order:
        node = graph.nodes[nid]
        spec = catalog.kind(node.kind)
        fill = ROLE_FILL.get(spec.role, "#fff") if spec else "#fde7e7"
        stroke = "#1f7a6d" if spec and spec.exportable else ("#a86b00" if spec else "#b3261e")
        label = spec.label if spec else f"unknown kind {node.kind}"
        if graph.children.get(nid):
            x1, y1, x2, y2 = boxes[nid]
            parts.append(f'<rect x="{x1}" y="{y1}" width="{x2 - x1}" height="{y2 - y1}" rx="10" fill="{fill}" '
                         f'stroke="{stroke}" stroke-width="1.5" fill-opacity="0.65"/>')
            parts.append(f'<text x="{x1 + 12}" y="{y1 + 18}" font-weight="bold">{escape(node.name[:40])}</text>')
            parts.append(f'<text x="{x1 + 12}" y="{y1 + 32}" fill="#555" font-size="11">{escape(label[:40])}</text>')
    for e in sorted(graph.edges, key=lambda e: e.id):
        if e.kind == "contains":
            continue
        (x1, y1), (x2, y2) = placed[e.source], placed[e.target]
        dash = ' stroke-dasharray="5,4"' if e.kind in ("attaches", "associates") else ""
        color = "#1f7a6d" if e.kind == "traffic" else ("#a86b00" if e.kind == "depends_on" else "#8a8f98")
        parts.append(f'<line x1="{x1 + NODE_W // 2}" y1="{y1 + NODE_H // 2}" x2="{x2 + NODE_W // 2}" '
                     f'y2="{y2 + NODE_H // 2}" stroke="{color}" stroke-width="1.5"{dash}/>')
    for nid in order:
        if graph.children.get(nid):
            continue
        node = graph.nodes[nid]
        spec = catalog.kind(node.kind)
        x, y = placed[nid]
        fill = ROLE_FILL.get(spec.role, "#fff") if spec else "#fde7e7"
        stroke = "#1f7a6d" if spec and spec.exportable else ("#a86b00" if spec else "#b3261e")
        parts.append(f'<rect x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
        parts.append(f'<text x="{x + 10}" y="{y + 24}" font-weight="bold">{escape(node.name[:28])}</text>')
        label = spec.label if spec else f"unknown kind {node.kind}"
        parts.append(f'<text x="{x + 10}" y="{y + 44}" fill="#555">{escape(label[:32])}</text>')
        if statuses and nid in statuses:
            parts.append(f'<circle cx="{x + NODE_W - 14}" cy="{y + 14}" r="6" fill="{STATUS_COLOR.get(statuses[nid], "#666")}"/>')
    parts.append("</svg>")
    return "".join(parts)


def worst_status_by_node(validation_result: dict) -> dict[str, str]:
    rank = {"FAIL": 3, "ERROR": 3, "UNKNOWN": 2, "PASS": 1}
    out: dict[str, str] = {}
    for f in validation_result.get("findings", []):
        if f.get("suppressed"):
            continue
        for nid in f.get("nodes", []):
            if rank.get(f["status"], 0) > rank.get(out.get(nid, ""), 0):
                out[nid] = f["status"]
    return out


def _md(text: str) -> str:
    """Neutralise Markdown/HTML control characters in user text."""
    out = str(text).replace("\\", "\\\\")
    for ch in "`*_[]<>|#":
        out = out.replace(ch, "\\" + ch)
    return " ".join(out.split())


def render_markdown(project: dict, revision: dict, graph: Graph, catalog: Catalog, validation: dict,
                    scenarios: dict | None, notes: list[dict]) -> str:
    v = validation["result"]
    lines = [f"# {_md(project['title'])}", "",
             f"Revision `{revision['id']}` (#{revision['seq']}), semantic hash `{revision['semantic_hash']}`.  ",
             f"Catalog `{catalog.digest}`, rules `{v['rules_digest']}`, engine {v['engine_version']}.", "",
             "> Design-time checks on a pinned catalog subset. Not a live inventory, a security certification, "
             "a cost quote or proof that anything deploys. UNKNOWN means \"could not be checked\", never \"safe\".", "",
             "## Summary", "",
             f"- Nodes: {len(graph.nodes)}, relations: {len(graph.edges)}",
             f"- Blockers: {v['summary']['blockers']}, warnings: {v['summary']['warnings']}, "
             f"unknown: {v['summary']['unknown']}, accepted: {v['summary'].get('suppressed', 0)}",
             f"- Export: {'eligible (' + str(v['export']['provider']) + ')' if v['export']['eligible'] else 'not eligible'}",
             "", "## Rules", "", "| Rule | Meaning | Status | Subjects |", "|---|---|---|---|"]
    for r in v["rules"]:
        lines.append(f"| {r['rule']} | {_md(r['title'])} | {r['status']} | {r['subjects']} |")
    lines += ["", "## Findings", ""]
    if not v["findings"]:
        lines.append("No findings.")
    for f in v["findings"]:
        tag = " (accepted: " + _md(f["suppressed"]["reason"]) + ")" if f.get("suppressed") else ""
        lines.append(f"- **{f['rule']} {f['status']}** ({f['severity']}{', blocks export' if f['blocks_export'] else ''})"
                     f"{tag}: {_md(f['message'])}")
        if f.get("remediation"):
            lines.append(f"  - Fix: {_md(f['remediation'])}")
    if not v["export"]["eligible"]:
        lines += ["", "### Why export is blocked", ""] + [f"- {_md(r)}" for r in v["export"]["reasons"]]
    lines += ["", "## Failure scenarios", ""]
    if scenarios:
        for res in scenarios["result"]["results"]:
            lines.append(f"### {_md(res['scenario']['name'])}")
            lines.append("")
            if not res["affected"]:
                lines.append("- Everything stays up.")
            for a in res["affected"]:
                lines.append(f"- {_md(a['name'])}: **{a['state']}** {_md(a['reason'])}")
            for c in res["capacity"]:
                lines.append(f"- Capacity for {_md(graph.nodes[c['node']].name)}: **{c['status']}** "
                             f"({c['available']} of {c['needed']})")
            lines.append("")
    else:
        lines.append("No scenarios defined.")
    lines += ["", "## Review notes", ""] + ([f"- {_md(n['note'])}" for n in notes] or ["None."])
    return "\n".join(lines) + "\n"


def render_html(project: dict, revision: dict, graph: Graph, catalog: Catalog, validation: dict,
                scenarios: dict | None, notes: list[dict]) -> str:
    v = validation["result"]
    rows = "".join(
        f'<tr><td>{escape(r["rule"])}</td><td>{escape(r["title"])}</td>'
        f'<td style="color:{STATUS_COLOR.get(r["status"], "#000")};font-weight:bold">{escape(r["status"])}</td>'
        f'<td>{r["subjects"]}</td></tr>'
        for r in v["rules"]
    )
    findings = "".join(
        f'<li><b>{escape(f["rule"])} {escape(f["status"])}</b> ({escape(f["severity"])}'
        f'{", blocks export" if f["blocks_export"] else ""}): {escape(f["message"])}'
        + (f'<br><i>Fix:</i> {escape(f["remediation"])}' if f["remediation"] else "") + "</li>"
        for f in v["findings"]
    ) or "<li>No findings.</li>"
    export = v["export"]
    export_html = ("<p>Eligible for network-module export (" + escape(str(export["provider"])) + ").</p>"
                   if export["eligible"] else
                   "<p>Not eligible for export:</p><ul>" + "".join(f"<li>{escape(r)}</li>" for r in export["reasons"]) + "</ul>")
    scen_html = "<p>No scenarios defined.</p>"
    if scenarios:
        s = scenarios["result"]
        blocks = []
        for res in s["results"]:
            items = "".join(f'<li>{escape(a["name"])}: <b>{escape(a["state"])}</b> {escape(a["reason"])}</li>'
                            for a in res["affected"]) or "<li>Everything stays up.</li>"
            caps = "".join(f'<li>capacity for {escape(graph.nodes[c["node"]].name)}: <b>{escape(c["status"])}</b> '
                           f'({escape(str(c["available"]))} of {escape(c["needed"])}) {escape(c["note"])}</li>'
                           for c in res["capacity"])
            blocks.append(f'<h3>{escape(res["scenario"]["name"])}</h3><ul>{items}{caps}</ul>')
        scen_html = "".join(blocks) + f'<p class="note">{escape(s["baseline"]["note"])}</p>' if blocks else scen_html
    notes_html = "".join(f"<li>{escape(n['note'])}</li>" for n in notes) or "<li>None.</li>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<title>Architekt report: {escape(project["title"])}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:1000px;margin:2rem auto;color:#1c1f24;padding:0 1rem}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left}}
.ident{{font-family:monospace;font-size:12px;color:#555}}.note{{color:#666;font-size:13px}}
.diagram{{overflow:auto;border:1px solid #ddd;padding:8px;background:#fbfaf6}}
</style></head><body>
<h1>{escape(project["title"])}</h1>
<p class="ident">revision {escape(revision["id"])} (#{revision["seq"]}) &middot; semantic hash {escape(revision["semantic_hash"])}<br>
catalog {escape(catalog.digest)} &middot; rules {escape(v["rules_digest"])} &middot; engine {escape(v["engine_version"])}</p>
<p class="note">Scope: design-time checks on a pinned catalog subset. Not a live inventory, not a security certification,
not a cost quote and not proof that anything deploys. UNKNOWN means "could not be checked", never "safe".</p>
<h2>Diagram</h2><div class="diagram">{render_svg(graph, catalog, revision["layout"], worst_status_by_node(v))}</div>
<h2>Validation</h2><table><tr><th>Rule</th><th>Meaning</th><th>Status</th><th>Subjects</th></tr>{rows}</table>
<h3>Findings</h3><ul>{findings}</ul>
<h2>Export</h2>{export_html}
<h2>Failure scenarios</h2>{scen_html}
<h2>Review notes</h2><ul>{notes_html}</ul>
</body></html>
"""
