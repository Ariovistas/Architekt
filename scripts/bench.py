#!/usr/bin/env python3
"""Measure the Architekt engines on synthetic designs and write docs/benchmarks.md plus an SVG chart.

    python scripts/bench.py            # full run, writes docs/benchmarks.md and docs/images/bench.svg
    python scripts/bench.py --quick    # smaller sizes, prints only

Sizes go up to the graph limit (500 nodes). Times are the median of several runs on one machine;
treat them as orders of magnitude, not promises.
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import time
import uuid
from pathlib import Path

from architekt import __version__, layout, netmath, scenarios, validation
from architekt.catalog import load_catalog
from architekt.compiler import compile_module
from architekt.graph import parse_graph

ROOT = Path(__file__).resolve().parents[1]


def _id() -> str:
    return str(uuid.uuid4())


def network_design(n_nodes: int) -> dict:
    """VPCs of up to 60 subnets each, one route table and one security group per VPC."""
    nodes, edges = [], []
    vpc_count = 0
    while len(nodes) < n_nodes:
        vpc = {"id": _id(), "kind": "aws.vpc", "name": f"vpc-{vpc_count}",
               "properties": {"region": "us-east-1", "cidr": f"10.{vpc_count}.0.0/16"}}
        rt = {"id": _id(), "kind": "aws.route_table", "name": f"rt-{vpc_count}", "properties": {}}
        sg = {"id": _id(), "kind": "aws.security_group", "name": f"https-{vpc_count}",
              "properties": {"ingress": [{"protocol": "tcp", "port": 443, "source": f"10.{vpc_count}.0.0/16",
                                          "description": "HTTPS inside the VPC"}]}}
        nodes += [vpc, rt, sg]
        edges += [{"id": _id(), "kind": "contains", "source": vpc["id"], "target": x["id"], "properties": {}} for x in (rt, sg)]
        for i in range(min(60, n_nodes - len(nodes))):
            sub = {"id": _id(), "kind": "aws.subnet", "name": f"s-{vpc_count}-{i}",
                   "properties": {"zone": "us-east-1a" if i % 2 else "us-east-1b", "cidr": f"10.{vpc_count}.{i}.0/24"}}
            nodes.append(sub)
            edges.append({"id": _id(), "kind": "contains", "source": vpc["id"], "target": sub["id"], "properties": {}})
            edges.append({"id": _id(), "kind": "associates", "source": rt["id"], "target": sub["id"], "properties": {}})
        vpc_count += 1
    return {"schema_version": 1, "nodes": nodes[:n_nodes], "edges": [e for e in edges if e["target"] in
            {n["id"] for n in nodes[:n_nodes]} and e["source"] in {n["id"] for n in nodes[:n_nodes]}],
            "requirements": [], "scenarios": []}


def service_design(n_nodes: int) -> dict:
    """Layers of services; each needs 1 of 2 services in the layer below, spread over three zones."""
    zones = ["us-east-1a", "us-east-1b", "us-east-1c"]
    nodes, reqs, edges = [], [], []
    width = 10
    for i in range(n_nodes):
        kind = "generic.database" if i < width else "generic.service"
        nodes.append({"id": _id(), "kind": kind, "name": f"n{i}", "properties": {"zone": zones[i % 3]}})
        if i >= width:
            below = [nodes[i - width]["id"], nodes[i - width + (1 if (i % width) < width - 1 else -1)]["id"]]
            reqs.append({"id": _id(), "node": nodes[i]["id"], "k": 1, "members": below})
            for b in below:
                edges.append({"id": _id(), "kind": "traffic", "source": nodes[i]["id"], "target": b, "properties": {}})
    return {"schema_version": 1, "nodes": nodes, "edges": edges, "requirements": reqs, "scenarios": []}


def timed(fn, repeat: int) -> float:
    runs = []
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        runs.append((time.perf_counter() - t) * 1000)
    return statistics.median(runs)


def overlap_items(n: int):
    """n distinct /24s plus one /20 per 100 of them, so about 1 in 100 prefixes overlaps 16 others."""
    items = []
    for i in range(n):
        items.append((f"p{i}", netmath.parse_prefix(f"10.{(i // 256) % 256}.{i % 256}.0/24").prefix))
        if i % 100 == 0:
            items.append((f"w{i}", netmath.parse_prefix(f"10.{(i // 256) % 256}.{(i % 256) & 0xF0}.0/20").prefix))
    return items


def run(sizes: list[int], repeat: int) -> dict:
    catalog = load_catalog()
    rows = []
    for n in sizes:
        net = network_design(n)
        svc = service_design(n)
        g_net = parse_graph(net, catalog)
        g_svc = parse_graph(svc, catalog)
        report = validation.validate(g_net, catalog)
        row = {
            "nodes": n,
            "parse_ms": timed(lambda net=net: parse_graph(net, catalog), repeat),
            "validate_ms": timed(lambda g=g_net: validation.validate(g, catalog), repeat),
            "layout_ms": timed(lambda g=g_net: layout.auto_layout(g), repeat),
            "compile_ms": timed(lambda g=g_net, r=report: compile_module(g, catalog, r), repeat)
            if report["export"]["eligible"] else None,
            "sweep_ms": timed(lambda g=g_svc: scenarios.sweep(g, catalog), max(1, repeat // 2)),
            "blockers": report["summary"]["blockers"],
        }
        rows.append(row)
        print(json.dumps({k: (round(v, 1) if isinstance(v, float) else v) for k, v in row.items()}))
    overlaps = []
    for n in (1_000, 10_000, 60_000):
        items = overlap_items(n)
        overlaps.append({"prefixes": n, "ms": timed(lambda items=items: netmath.find_overlaps(items, cap=10**9), 3)})
        print(json.dumps(overlaps[-1]))
    return {"rows": rows, "overlaps": overlaps}


def svg_chart(rows: list[dict]) -> str:
    series = [("validate_ms", "validate", "#1f7a6d"), ("sweep_ms", "failure sweep", "#b3261e"),
              ("layout_ms", "auto layout", "#3b5bdb"), ("compile_ms", "compile .tf.json", "#a86b00")]
    w, h, left, bottom, top, right = 640, 340, 56, 40, 28, 150
    xs = [r["nodes"] for r in rows]
    # Log scale: validation is milliseconds while the sweep is about a second at 500 nodes.
    vals = [r[k] for r in rows for k, _, _ in series if r[k]]
    lo, hi = math.floor(math.log10(min(vals))), max(1, math.ceil(math.log10(max(vals))))
    def px(x):
        return left + (x - xs[0]) / max(1, xs[-1] - xs[0]) * (w - left - right)
    def py(y):
        return h - bottom - (math.log10(max(y, 10 ** lo)) - lo) / (hi - lo) * (h - bottom - top)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
           'font-family="system-ui, sans-serif" font-size="12">',
           f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
           f'<text x="{left}" y="16" font-weight="600">Engine time vs design size (median ms, log scale)</text>']
    for e in range(lo, hi + 1):
        y = 10 ** e
        out.append(f'<line x1="{left}" x2="{w - right}" y1="{py(y):.1f}" y2="{py(y):.1f}" stroke="#e5e7eb"/>')
        out.append(f'<text x="{left - 6}" y="{py(y) + 4:.1f}" text-anchor="end" fill="#555">{y:g}</text>')
    for x in xs:
        out.append(f'<text x="{px(x):.1f}" y="{h - bottom + 16}" text-anchor="middle" fill="#555">{x}</text>')
    out.append(f'<text x="{(left + w - right) / 2}" y="{h - 6}" text-anchor="middle" fill="#555">nodes in the design</text>')
    for i, (key, label, color) in enumerate(series):
        pts = [(px(r["nodes"]), py(r[key])) for r in rows if r[key] is not None]
        out.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="'
                   + " ".join(f"{a:.1f},{b:.1f}" for a, b in pts) + '"/>')
        for a, b in pts:
            out.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3" fill="{color}"/>')
        ly = top + 20 + i * 20
        out.append(f'<rect x="{w - right + 16}" y="{ly - 9}" width="12" height="4" fill="{color}"/>')
        out.append(f'<text x="{w - right + 34}" y="{ly - 3}" fill="#222">{label}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def markdown(result: dict) -> str:
    lines = ["# Benchmarks", "",
             f"Architekt {__version__}, Python {platform.python_version()}, {platform.machine()}. "
             "Generated by `python scripts/bench.py`; median of repeated runs on one machine.", "",
             "![Engine time vs design size](images/bench.svg)", "",
             "Synthetic designs: *network* = AWS VPCs with up to 60 subnets each, a route table and a security "
             "group; *service* = layered services where each needs 1 of 2 dependencies, spread over three zones.", "",
             "| nodes | parse | validate (28 rules) | auto layout | compile .tf.json | failure sweep |",
             "|---:|---:|---:|---:|---:|---:|"]
    for r in result["rows"]:
        comp = f"{r['compile_ms']:.1f} ms" if r["compile_ms"] is not None else "n/a"
        lines.append(f"| {r['nodes']} | {r['parse_ms']:.1f} ms | {r['validate_ms']:.1f} ms | {r['layout_ms']:.1f} ms | "
                     f"{comp} | {r['sweep_ms']:.1f} ms |")
    lines += ["", "CIDR overlap search (sort and sweep; distinct /24s plus one overlapping /20 per 100):", "",
              "| prefixes | time |", "|---:|---:|"]
    for o in result["overlaps"]:
        lines.append(f"| {o['prefixes']:,} | {o['ms']:.1f} ms |")
    lines += ["", "Notes:", "",
              "- 500 nodes is the graph limit, so every design the studio accepts validates in well under a second here.",
              "- The failure sweep removes every zone, region and shared component in turn and re-evaluates the "
              "k-of-n requirements each time, so it grows faster than validation. It runs as a background job in the studio.",
              "- Numbers are from a container, not a tuned machine. Re-run the script to get your own.", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    sizes = [50, 100, 200] if args.quick else [50, 100, 200, 300, 400, 500]
    result = run(sizes, repeat=3 if args.quick else 7)
    if args.quick:
        return 0
    (ROOT / "docs" / "images").mkdir(parents=True, exist_ok=True)
    (ROOT / "docs" / "images" / "bench.svg").write_text(svg_chart(result["rows"]), encoding="utf-8")
    (ROOT / "docs" / "benchmarks.md").write_text(markdown(result), encoding="utf-8")
    print("wrote docs/benchmarks.md and docs/images/bench.svg")
    return 0


if __name__ == "__main__":
    sys.exit(main())
