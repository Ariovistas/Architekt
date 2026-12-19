"""Command line for Architekt: demo, serve, validate, scenarios, sweep, cost, export, reports, backup, doctor."""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

from . import __version__, compiler, cost, diff, interchange, scenarios, validation, worker
from .canonical import loads_strict
from .catalog import load_catalog
from .errors import ArchitektError
from .graph import parse_graph
from .service import Studio, default_rate_card
from .store import restore_backup, verify_backup
from .templates import list_templates

DEFAULT_DATA = os.environ.get("ARCHITEKT_DATA", str(Path.home() / ".architekt"))


def _read_json(path: str):
    data = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
    return loads_strict(data)


def _graph_from_file(path: str) -> dict:
    doc = _read_json(path)
    # Accept either a bare graph or a template/revision document with "graph" inside.
    return doc["graph"] if isinstance(doc, dict) and "graph" in doc and "nodes" not in doc else doc


def _print_findings(report: dict, out) -> None:
    s = report["summary"]
    print(f"  {s['blockers']} blocker(s), {s['warnings']} warning(s); rules: "
          + ", ".join(f"{k} {v}" for k, v in sorted(s["rules"].items())), file=out)
    for f in report["findings"]:
        print(f"  [{f['status']}] {f['rule']}: {f['message']}", file=out)
        if f.get("remediation"):
            print(f"      fix: {f['remediation']}", file=out)


def _print_scenarios(result: dict, out) -> None:
    print(f"  {result['baseline']['note']}", file=out)
    for res in result["results"]:
        print(f"  Scenario: {res['scenario']['name']}", file=out)
        for a in res["affected"]:
            print(f"    {a['state']:<7} {a['name']}: {a['reason']}", file=out)
        for c in res["capacity"]:
            print(f"    capacity {c['status']}: {c['available']} of {c['needed']} {c['note']}".rstrip(), file=out)


def _print_cost(result: dict, out) -> None:
    rc = result["rate_card"]
    if rc.get("illustrative"):
        print("  Rates: illustrative sample rates, not real prices.", file=out)
    for line in result["lines"]:
        amount = line.get("amount") or "-"
        print(f"    {line['status']:<16} {line['key']:<22} {amount:>9}  {line.get('note', '')}".rstrip(), file=out)
    state = "complete" if result["complete"] else f"INCOMPLETE ({len(result['missing_lines'])} line(s) unpriced)"
    print(f"  Known subtotal: {result['known_subtotal']} {result['currency']} per {result['period']}, {state}", file=out)


# ---------------------------------------------------------------------------
def cmd_demo(args) -> int:
    """The plan's first slice, end to end, against a throwaway data directory."""
    out = sys.stdout
    data_dir = args.data or tempfile.mkdtemp(prefix="architekt-demo-")
    studio = Studio(data_dir)
    outdir = Path(args.out or Path(data_dir) / "export")
    print(f"Architekt {__version__} demo (data in {data_dir})\n", file=out)

    print("1. Create an AWS VPC with two private subnets from a template", file=out)
    project = studio.create_project("Demo: AWS private network", "aws-private-network")
    head = studio.store.get_revision(project["head_revision"])
    for n in head["graph"]["nodes"]:
        props = {k: v for k, v in n["properties"].items() if k in ("region", "zone", "cidr")}
        print(f"   {n['name']:<12} {n['kind']:<18} {props}", file=out)

    print("\n2. Introduce an overlap: move app-b into app-a's range (10.20.1.128/25)", file=out)
    broken = copy.deepcopy(head["graph"])
    app_b = next(n for n in broken["nodes"] if n["name"] == "app-b")
    app_b["properties"]["cidr"] = "10.20.1.128/25"
    rev2 = studio.save_revision(project["id"], head["id"], broken, head["layout"], "Overlap on purpose")
    val2 = studio.validate_revision(rev2["id"])
    _print_findings(val2["result"], out)
    try:
        studio.export(rev2["id"], val2["id"])
        print("   ERROR: export should have been blocked", file=out)
        return 1
    except ArchitektError as exc:
        print(f"   Export blocked: {'; '.join(exc.to_dict().get('reasons', [exc.message]))}", file=out)

    print("\n3. Fix it (10.20.2.0/24), save a new revision, validate again", file=out)
    fixed = copy.deepcopy(broken)
    next(n for n in fixed["nodes"] if n["name"] == "app-b")["properties"]["cidr"] = "10.20.2.0/24"
    rev3 = studio.save_revision(project["id"], rev2["id"], fixed, head["layout"], "Fix overlap")
    val3 = studio.validate_revision(rev3["id"])
    _print_findings(val3["result"], out)

    print("\n4. Compare revisions 2 and 3", file=out)
    d = studio.diff(rev2["id"], rev3["id"])
    for _part, x in d["semantic"].items():
        for c in x["changed"]:
            for ch in c["changes"]:
                print(f"   ~ {c['label']}: {ch['field']} {ch['before']} -> {ch['after']}", file=out)
    print(f"   layout moved: {len(d['layout']['moved'])} component(s)", file=out)

    print("\n5. Export a deterministic .tf.json module and check it", file=out)
    art = studio.export(rev3["id"], val3["id"])
    art = studio.validate_artifact(art["id"])
    files = worker.read_bundle(studio.store.artifact_bytes(art["id"]))
    outdir.mkdir(parents=True, exist_ok=True)
    for name, data in sorted(files.items()):
        (outdir / name).write_bytes(data)
    (outdir / "architekt-module.zip").write_bytes(studio.store.artifact_bytes(art["id"]))
    v = art["validation"]
    print(f"   {len(art['manifest']['resource_order'])} resources, sha256 {art['content_sha256'][:16]}...", file=out)
    print(f"   structure: {v['structure']['status']}; OpenTofu schema: {v['schema']['status']}"
          + (f" ({v['schema']['reason']})" if v["schema"].get("reason") else ""), file=out)
    print(f"   written to {outdir}/main.tf.json", file=out)
    again = compiler.bundle_zip(compiler.compile_module(studio.graph_of(studio.store.get_revision(rev3["id"])),
                                                         studio.catalog, val3["result"])["files"])
    print(f"   rebuilt byte-identical: {again == studio.store.artifact_bytes(art['id'])}", file=out)

    print("\n6. Concept design: zone-loss scenarios and a cost estimate", file=out)
    concept = studio.create_project("Demo: redundant service", "conceptual-redundant-service")
    crev = concept["head_revision"]
    _print_findings(studio.validate_revision(crev)["result"], out)
    _print_scenarios(studio.run_scenarios(crev)["result"], out)
    assumptions = _example_assumptions()
    _print_cost(studio.estimate_cost(crev, assumptions)["result"], out)


    print("\n7. Sweep every zone, region and shared component for single points of failure", file=out)
    sw = studio.run_sweep(crev)["result"]
    _print_sweep(sw, out)

    print("\n8. Accept a reviewed risk with an expiring suppression", file=out)
    chead = studio.store.get_revision(crev)
    accepted = copy.deepcopy(chead["graph"])
    accepted["suppressions"] = [{"id": "5b1d7c1e-3f0a-4c55-9e2a-6d2f9a1b0c01", "rule": "RES-002", "node": None,
                                 "reason": "Single orders database accepted for the pilot; replica planned for Q2.",
                                 "expires": "2099-06-30"}]
    rev_acc = studio.save_revision(concept["id"], crev, accepted, chead["layout"], "Accept shared database risk")
    acc = studio.validate_revision(rev_acc["id"])["result"]
    row = next(r for r in acc["rules"] if r["rule"] == "RES-002")
    print(f"   RES-002 now {row['status']} ({acc['summary']['suppressed']} finding accepted, reason recorded)", file=out)

    print("\n9. Reports: HTML, Markdown, SVG and a verifiable bundle; design round trip", file=out)
    report_path = outdir / "report.html"
    report_path.write_text(studio.report_html(rev3["id"]), encoding="utf-8")
    (outdir / "report.md").write_text(studio.report_markdown(rev3["id"]), encoding="utf-8")
    (outdir / "diagram.svg").write_text(studio.report_svg(rev3["id"]), encoding="utf-8")
    bundle = studio.report_bundle(rev3["id"])
    (outdir / "report-bundle.zip").write_bytes(bundle)
    check = interchange.verify_bundle(bundle)
    print(f"   bundle verified: {check['ok']} ({len(check['files'])} files + manifest)", file=out)
    tampered = bytearray(bundle)
    tampered[len(tampered) // 3] ^= 0x01
    print(f"   one flipped byte detected: {not interchange.verify_bundle(bytes(tampered))['ok']}", file=out)
    design = studio.export_design(rev3["id"])
    (outdir / "design.json").write_text(json.dumps(design, indent=2, sort_keys=True), encoding="utf-8")
    concept_design = studio.export_design(crev)
    imported = studio.import_design(json.dumps(concept_design))
    same = studio.store.get_revision(imported["head_revision"])
    before_keys = _finding_keys(studio.validate_revision(crev)["result"], studio.store.get_revision(crev))
    after_keys = _finding_keys(studio.validate_revision(same["id"])["result"], same)
    print(f"   concept design re-imported with fresh IDs; same {len(after_keys)} findings: {before_keys == after_keys}",
          file=out)
    print(f"\nHTML report: {report_path}", file=out)
    print("Nothing was deployed. Architekt never runs plan or apply and makes no network calls.", file=out)
    return 0


def _finding_keys(result: dict, revision: dict) -> list:
    names = {n["id"]: n["name"] for n in revision["graph"]["nodes"]}
    return sorted((f["rule"], f["status"], tuple(sorted(names.get(x, x) for x in f["nodes"]))) for f in result["findings"])


def _print_sweep(result: dict, out) -> None:
    print(f"  {len(result['cases'])} cases checked", file=out)
    for c in result["cases"]:
        if c["down"] or c["unknown"] or c["insufficient_capacity"]:
            names = ", ".join(d["name"] for d in c["down"]) or "-"
            print(f"    {c['label']}: down {names}"
                  + (f"; unknown {len(c['unknown'])}" if c["unknown"] else "")
                  + (f"; capacity short {len(c['insufficient_capacity'])}" if c["insufficient_capacity"] else ""), file=out)
    spof = result["single_points_of_failure"]
    print("  single points of failure: " + (", ".join(f"{s['name']} (takes down {', '.join(s['takes_down'])})"
                                                   for s in spof) if spof else "none found"), file=out)


def _example_assumptions() -> dict:
    here = Path(__file__).resolve()
    for base in (here.parents[2], Path.cwd()):
        p = base / "examples" / "checkout-month.assumptions.json"
        if p.exists():
            return loads_strict(p.read_bytes())
    from importlib import resources
    return loads_strict((resources.files("architekt") / "rates_data" / "checkout-month.assumptions.json").read_bytes())


def cmd_serve(args) -> int:
    import uvicorn

    from .api import create_app
    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.i_understand_no_auth:
        print("Refusing to listen beyond loopback. Architekt has no user accounts; see SECURITY.md.", file=sys.stderr)
        return 2
    extra = {h.strip() for h in os.environ.get("ARCHITEKT_ALLOWED_HOSTS", "").split(",") if h.strip()}
    app = create_app(args.data, allowed_hosts={args.host, "127.0.0.1", "localhost", *extra}, port=args.port)
    print(f"Architekt studio on http://{args.host}:{args.port}/  (data: {args.data})")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_validate(args) -> int:
    catalog = load_catalog()
    graph = parse_graph(_graph_from_file(args.file), catalog)
    report = validation.validate(graph, catalog)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_findings(report, sys.stdout)
        e = report["export"]
        print("  export: " + ("eligible (" + e["provider"] + ")" if e["eligible"] else "blocked: " + "; ".join(e["reasons"])))
    return 1 if report["summary"]["blockers"] else 0


def cmd_scenarios(args) -> int:
    catalog = load_catalog()
    result = scenarios.run_all(parse_graph(_graph_from_file(args.file), catalog), catalog)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        _print_scenarios(result, sys.stdout)
    return 0


def cmd_cost(args) -> int:
    catalog = load_catalog()
    graph = parse_graph(_graph_from_file(args.file), catalog)
    card = cost.parse_rate_card(_read_json(args.rates) if args.rates else default_rate_card())
    result = cost.estimate(graph, catalog, cost.parse_assumptions(_read_json(args.assumptions)), card)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        _print_cost(result, sys.stdout)
    return 0 if result["complete"] else 3


def cmd_export(args) -> int:
    catalog = load_catalog()
    graph = parse_graph(_graph_from_file(args.file), catalog)
    report = validation.validate(graph, catalog)
    if not report["export"]["eligible"]:
        _print_findings(report, sys.stderr)
        print("export blocked: " + "; ".join(report["export"]["reasons"]), file=sys.stderr)
        return 1
    built = compiler.compile_module(graph, catalog, report)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in sorted(built["files"].items()):
        (out / name).write_bytes(data)
    bundle = compiler.bundle_zip(built["files"])
    (out / "architekt-module.zip").write_bytes(bundle)
    v = worker.validate_bundle(bundle)
    print(f"wrote {out}/main.tf.json ({len(built['manifest']['resource_order'])} resources); "
          f"structure {v['structure']['status']}, schema {v['schema']['status']}")
    return 0


def cmd_templates(args) -> int:
    from .templates import load_template
    if args.write:
        tpl = load_template(args.write)
        print(json.dumps(tpl["graph"], indent=2, sort_keys=True))
        return 0
    for t in list_templates():
        print(f"{t['id']:<30} {t['title']}{'' if t['exportable'] else ' (concept)'}")
    return 0


def cmd_backup(args) -> int:
    studio = Studio(args.data)
    manifest = studio.store.backup(args.dest)
    print(f"backup written to {args.dest}: {len(manifest['revisions'])} revisions, {len(manifest['artifacts'])} artifacts")
    return 0


def cmd_verify_backup(args) -> int:
    result = verify_backup(args.dest)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("ok") else 1


def cmd_rules(args) -> int:
    rules = validation.rules_metadata()
    if args.json:
        print(json.dumps(rules, indent=2, sort_keys=True))
        return 0
    for r in rules:
        print(f"{r['id']:<10} {r['severity']:<8} {'blocks export' if r['blocks_export'] else '':<14} {r['title']}")
    return 0


def cmd_sweep(args) -> int:
    catalog = load_catalog()
    result = scenarios.sweep(parse_graph(_graph_from_file(args.file), catalog), catalog)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        _print_sweep(result, sys.stdout)
    return 4 if result["single_points_of_failure"] and args.fail_on_spof else 0


def cmd_diff(args) -> int:
    catalog = load_catalog()
    docs = []
    for path in (args.before, args.after):
        parsed = parse_graph(_graph_from_file(path), catalog)
        docs.append({"id": path, "graph": parsed.to_dict(), "layout": {"positions": {}},
                     "semantic_hash": parsed.semantic_hash(), "layout_hash": "", "catalog_digest": catalog.digest})
    result = diff.diff_revisions(*docs)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    changed = False
    for part, x in result["semantic"].items():
        for item in x["added"]:
            changed = True
            print(f"+ {part[:-1] if part.endswith('s') else part}: {item['label']}")
        for item in x["removed"]:
            changed = True
            print(f"- {part[:-1] if part.endswith('s') else part}: {item['label']}")
        for c in x["changed"]:
            for ch in c["changes"]:
                changed = True
                print(f"~ {c['label']}: {ch['field']} {ch['before']} -> {ch['after']}")
    if not changed:
        print("no semantic changes")
    return 0


def cmd_netplan(args) -> int:
    catalog = load_catalog()
    graph = parse_graph(_graph_from_file(args.file), catalog)
    match = [n for n in graph.nodes.values() if n.name == args.network or n.id == args.network]
    if len(match) != 1:
        print(f"error: no single node named {args.network!r}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        result = Studio(tmp).suggest_cidr(graph.to_dict(), match[0].id, args.prefix)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"{args.network}: {result['outer']}, {len(result['used'])} block(s) in use")
        print(f"  next free /{args.prefix}: {result['next'] or 'none left'}")
        print("  free blocks: " + ", ".join(result["free"]))
    return 0 if result["next"] else 5


def _studio_with(graph_doc: dict, title: str) -> tuple[Studio, dict, str]:
    tmp = tempfile.mkdtemp(prefix="architekt-cli-")
    studio = Studio(tmp)
    project = studio.create_project(title, graph_doc=graph_doc)
    return studio, project, project["head_revision"]


def cmd_report(args) -> int:
    studio, _, rid = _studio_with(_graph_from_file(args.file), args.title)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.html").write_text(studio.report_html(rid), encoding="utf-8")
    (out / "report.md").write_text(studio.report_markdown(rid), encoding="utf-8")
    (out / "diagram.svg").write_text(studio.report_svg(rid), encoding="utf-8")
    (out / "report-bundle.zip").write_bytes(studio.report_bundle(rid))
    print(f"wrote report.html, report.md, diagram.svg and report-bundle.zip to {out}")
    return 0


def cmd_verify_bundle(args) -> int:
    result = interchange.verify_bundle(Path(args.bundle).read_bytes())
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


def cmd_import(args) -> int:
    studio = Studio(args.data)
    project = studio.import_design(Path(args.file).read_bytes())
    print(f"imported {project['title']!r} as project {project['id']} (fresh IDs)")
    return 0


def cmd_cost_compare(args) -> int:
    graph_a, graph_b = _graph_from_file(args.before), _graph_from_file(args.after)
    with tempfile.TemporaryDirectory() as tmp:
        studio = Studio(tmp)
        a = studio.create_project("before", graph_doc=graph_a)["head_revision"]
        b = studio.create_project("after", graph_doc=graph_b)["head_revision"]
        result = studio.compare_cost(a, b, _read_json(args.assumptions), _read_json(args.rates) if args.rates else None)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    for line in result["aligned"]:
        print(f"  {line['key']:<24} {line['a']:>10} -> {line['b']:>10}  ({line['delta']})")
    for line in result["unaligned"]:
        print(f"  {line['key']:<24} {line['a']:>10} -> {line['b']:>10}  (not compared)")
    print(f"  aligned delta: {result['aligned_delta']} {result['currency']}. {result['note']}")
    return 0


def cmd_restore(args) -> int:
    result = restore_backup(args.backup, args.target)
    print(f"restored {result['revisions']} revisions and {result['artifacts']} artifacts into {result['data_dir']}")
    return 0


def cmd_doctor(args) -> int:
    result = Studio(args.data).doctor()
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        h = result["health"]
        print(f"architekt {result['version']}  schema {h['schema_version']}  integrity {h['integrity']}")
        print("  " + ", ".join(f"{k} {v}" for k, v in h["counts"].items()))
        print(f"  free disk {h['disk_free_mb']} MB; catalogs stored {result['catalog']['stored']}")
        print("  OK" if result["ok"] else "  problems: " + "; ".join(result["problems"]))
    return 0 if result["ok"] else 1


def cmd_seed(args) -> int:
    """Create one project per template, each with a saved validation, so the studio has something to show."""
    studio = Studio(args.data)
    existing = {p["title"] for p in studio.store.list_projects()}
    made = 0
    for t in list_templates():
        title = f"Sample: {t['title']}"
        if title in existing:
            continue
        project = studio.create_project(title, t["id"])
        result = studio.validate_revision(project["head_revision"])["result"]["summary"]
        print(f"{title:<48} {result['findings']} finding(s), {result['blockers']} blocking")
        made += 1
    print(f"created {made} sample project(s) in {args.data}" if made else "samples already present")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="architekt", description="Offline visual cloud-architecture design studio.")
    p.add_argument("--version", action="version", version=f"architekt {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="run the first slice end to end")
    d.add_argument("--data", help="data directory (default: a new temporary one)")
    d.add_argument("--out", help="where to write the exported module and report")
    d.set_defaults(fn=cmd_demo)

    s = sub.add_parser("serve", help="start the local web studio")
    s.add_argument("--data", default=DEFAULT_DATA)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8750)
    s.add_argument("--i-understand-no-auth", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_serve)

    for name, fn, helptext in (("validate", cmd_validate, "validate a graph JSON file"),
                               ("scenarios", cmd_scenarios, "run failure scenarios on a graph JSON file")):
        c = sub.add_parser(name, help=helptext)
        c.add_argument("file")
        c.add_argument("--json", action="store_true")
        c.set_defaults(fn=fn)

    c = sub.add_parser("cost", help="estimate cost for a graph and usage assumptions")
    c.add_argument("file")
    c.add_argument("--assumptions", required=True)
    c.add_argument("--rates", help="rate card JSON (default: illustrative sample rates)")
    c.add_argument("--json", action="store_true")
    c.set_defaults(fn=cmd_cost)

    e = sub.add_parser("export", help="validate a graph and write a .tf.json module")
    e.add_argument("file")
    e.add_argument("--out", required=True)
    e.set_defaults(fn=cmd_export)

    t = sub.add_parser("templates", help="list templates, or print one with --write ID")
    t.add_argument("--write", metavar="ID")
    t.set_defaults(fn=cmd_templates)

    b = sub.add_parser("backup", help="copy the database and artifacts to a new folder")
    b.add_argument("dest")
    b.add_argument("--data", default=DEFAULT_DATA)
    b.set_defaults(fn=cmd_backup)

    vb = sub.add_parser("verify-backup", help="check a backup folder against its manifest")
    vb.add_argument("dest")
    vb.set_defaults(fn=cmd_verify_backup)

    r = sub.add_parser("rules", help="list the validation rules")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_rules)

    sw = sub.add_parser("sweep", help="lose each zone, region and shared component in turn; list single points of failure")
    sw.add_argument("file")
    sw.add_argument("--json", action="store_true")
    sw.add_argument("--fail-on-spof", action="store_true", help="exit 4 when a single point of failure is found")
    sw.set_defaults(fn=cmd_sweep)

    df = sub.add_parser("diff", help="semantic diff of two graph files")
    df.add_argument("before")
    df.add_argument("after")
    df.add_argument("--json", action="store_true")
    df.set_defaults(fn=cmd_diff)

    np_ = sub.add_parser("netplan", help="suggest the next free CIDR block inside a network")
    np_.add_argument("file")
    np_.add_argument("--network", required=True, help="network node name or id")
    np_.add_argument("--prefix", type=int, default=24)
    np_.add_argument("--json", action="store_true")
    np_.set_defaults(fn=cmd_netplan)

    rp = sub.add_parser("report", help="write HTML, Markdown, SVG and a verifiable bundle for a graph")
    rp.add_argument("file")
    rp.add_argument("--out", required=True)
    rp.add_argument("--title", default="Architekt design")
    rp.set_defaults(fn=cmd_report)

    vbd = sub.add_parser("verify-bundle", help="check a report bundle against its manifest")
    vbd.add_argument("bundle")
    vbd.set_defaults(fn=cmd_verify_bundle)

    im = sub.add_parser("import", help="import an Architekt design document as a new project")
    im.add_argument("file")
    im.add_argument("--data", default=DEFAULT_DATA)
    im.set_defaults(fn=cmd_import)

    cc = sub.add_parser("cost-compare", help="compare cost estimates of two graph files")
    cc.add_argument("before")
    cc.add_argument("after")
    cc.add_argument("--assumptions", required=True)
    cc.add_argument("--rates")
    cc.add_argument("--json", action="store_true")
    cc.set_defaults(fn=cmd_cost_compare)

    rs = sub.add_parser("restore", help="restore a verified backup into a new, empty data folder")
    rs.add_argument("backup")
    rs.add_argument("target")
    rs.set_defaults(fn=cmd_restore)

    doc = sub.add_parser("doctor", help="check the data folder: integrity, disk, catalogs, interrupted work")
    doc.add_argument("--data", default=DEFAULT_DATA)
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(fn=cmd_doctor)

    sd = sub.add_parser("seed", help="create one sample project per template in a data folder")
    sd.add_argument("--data", required=True)
    sd.set_defaults(fn=cmd_seed)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except ArchitektError as exc:
        print(f"error ({exc.code}): {exc.message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
