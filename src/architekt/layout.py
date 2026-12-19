"""Deterministic auto-layout that respects containment.

Containers (networks, subnets) become boxes that hold their children; leaves sit in rows inside the
box. Positions are absolute canvas coordinates. The browser studio draws parents as groups and turns
child positions into parent-relative ones, so the stored layout stays one flat map.

The layout is presentation only. It never changes the semantic hash.
"""

from __future__ import annotations

from .graph import Graph

NODE_W, NODE_H = 200, 64
PAD, GAP, HEADER = 24, 24, 40
MAX_ROW = 3


def _measure(graph: Graph, nid: str, sizes: dict[str, tuple[int, int]]) -> tuple[int, int]:
    kids = sorted(graph.children.get(nid, ()), key=lambda c: (graph.nodes[c].kind, graph.nodes[c].name, c))
    if not kids:
        sizes[nid] = (NODE_W, NODE_H)
        return sizes[nid]
    dims = [_measure(graph, k, sizes) for k in kids]
    rows = [dims[i:i + MAX_ROW] for i in range(0, len(dims), MAX_ROW)]
    width = max(sum(w for w, _ in r) + GAP * (len(r) - 1) for r in rows) + 2 * PAD
    height = HEADER + sum(max(h for _, h in r) for r in rows) + GAP * (len(rows) - 1) + PAD
    sizes[nid] = (max(width, NODE_W), height)
    return sizes[nid]


def _place(graph: Graph, nid: str, x: int, y: int, sizes: dict, out: dict) -> None:
    out[nid] = {"x": x, "y": y}
    kids = sorted(graph.children.get(nid, ()), key=lambda c: (graph.nodes[c].kind, graph.nodes[c].name, c))
    cy = y + HEADER
    for i in range(0, len(kids), MAX_ROW):
        row = kids[i:i + MAX_ROW]
        cx = x + PAD
        for k in row:
            _place(graph, k, cx, cy, sizes, out)
            cx += sizes[k][0] + GAP
        cy += max(sizes[k][1] for k in row) + GAP


def auto_layout(graph: Graph) -> dict:
    """Return {"positions": {...}, "sizes": {...}}; sizes are advisory for drawing containers."""
    sizes: dict[str, tuple[int, int]] = {}
    roots = sorted((n for n in graph.nodes if graph.parent.get(n) is None),
                   key=lambda n: (0 if graph.children.get(n) else 1, graph.nodes[n].kind, graph.nodes[n].name, n))
    for r in roots:
        _measure(graph, r, sizes)
    out: dict[str, dict] = {}
    x, y, row_h = 40, 40, 0
    for r in roots:
        w, h = sizes[r]
        if x > 40 and x + w > 1600:
            x, y, row_h = 40, y + row_h + 60, 0
        _place(graph, r, x, y, sizes, out)
        x += w + 60
        row_h = max(row_h, h)
    return {"positions": dict(sorted(out.items())),
            "sizes": {k: {"w": w, "h": h} for k, (w, h) in sorted(sizes.items())}}


def tidy(graph: Graph) -> dict:
    """Layout document suitable for storing (positions only)."""
    return {"positions": auto_layout(graph)["positions"]}
