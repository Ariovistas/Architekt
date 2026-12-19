"""Application service: the one place that ties the store to the pure engines.

The API and the CLI both call this module, so they behave the same way.
"""

from __future__ import annotations

from datetime import date
from importlib import resources
from pathlib import Path

from . import __version__, compiler, cost, diff, interchange, layout, netmath, report, scenarios, validation, worker
from .canonical import digest, loads_strict, pretty_dumps
from .catalog import Catalog, build_catalog, load_catalog
from .errors import Conflict, ExportBlocked, InvalidInput, NotFound
from .graph import Graph, layout_hash, parse_graph, parse_layout
from .store import Store
from .templates import load_template, remap_ids

SCENARIO_ENGINE = "1.0.0"
COST_ENGINE = "1.0.0"
RATE_CARD_MAX_AGE_DAYS = 180

EMPTY_GRAPH = {"schema_version": 1, "nodes": [], "edges": [], "requirements": [], "scenarios": []}


def default_rate_card() -> dict:
    return loads_strict((resources.files("architekt") / "rates_data" / "illustrative-usd.json").read_bytes())


class Studio:
    def __init__(self, data_dir: str | Path, catalog: Catalog | None = None):
        self.catalog = catalog or load_catalog()
        self.store = Store(data_dir)
        self.store.put_catalog(self.catalog.digest, self.catalog.providers, self.catalog.versions)
        self._catalogs: dict[str, Catalog] = {self.catalog.digest: self.catalog}

    def catalog_for(self, digest_: str) -> Catalog:
        """The catalog a revision was saved against. Old revisions keep their meaning after upgrades."""
        if digest_ not in self._catalogs:
            body = self.store.get_catalog_body(digest_)
            if body is None:
                raise Conflict(f"catalog {digest_[:12]} is not stored here; migrate the revision to the current catalog",
                               code="catalog_missing")
            cat = build_catalog(body)
            if cat.digest != digest_:
                raise Conflict("stored catalog does not match its digest", code="catalog_corrupt")
            self._catalogs[digest_] = cat
        return self._catalogs[digest_]

    def catalog_of(self, revision: dict) -> Catalog:
        return self.catalog_for(revision["catalog_digest"])

    # ---- model helpers ----------------------------------------------------
    def parse(self, graph_doc, layout_doc=None) -> tuple[Graph, dict, dict]:
        graph = parse_graph(graph_doc, self.catalog)
        layout = parse_layout(layout_doc, graph)
        return graph, graph.to_dict(), layout

    def graph_of(self, revision: dict) -> Graph:
        return parse_graph(revision["graph"], self.catalog_of(revision))

    # ---- projects -----------------------------------------------------------
    def create_project(self, title: str, template_id: str | None = None, graph_doc=None, layout_doc=None) -> dict:
        if template_id:
            tpl = load_template(template_id)
            graph_doc, layout_doc = remap_ids(tpl["graph"], tpl["layout"])
            message = f"Created from template {template_id}"
        else:
            graph_doc = graph_doc if graph_doc is not None else EMPTY_GRAPH
            message = "Created"
        graph, gdoc, layout = self.parse(graph_doc, layout_doc)
        return self.store.create_project(title, gdoc, layout, graph.semantic_hash(), layout_hash(layout), self.catalog.digest, message)

    def duplicate_project(self, pid: str, title: str) -> dict:
        head = self.store.get_revision(self.store.get_project(pid)["head_revision"])
        gdoc, layout = remap_ids(head["graph"], head["layout"])
        graph, gdoc, layout = self.parse(gdoc, layout)
        return self.store.create_project(title, gdoc, layout, graph.semantic_hash(), layout_hash(layout),
                                         self.catalog.digest, f"Duplicated from project {pid}")

    def project_view(self, pid: str) -> dict:
        project = self.store.get_project(pid)
        head = self.store.get_revision(project["head_revision"])
        return {"project": project, "head": head, "catalog_digest": self.catalog.digest,
                "catalog_drift": head["catalog_digest"] != self.catalog.digest}

    def save_revision(self, pid: str, expected_head: str, graph_doc, layout_doc, message: str = "Saved") -> dict:
        graph, gdoc, layout = self.parse(graph_doc, layout_doc)
        return self.store.save_revision(pid, expected_head, gdoc, layout, graph.semantic_hash(), layout_hash(layout),
                                        self.catalog.digest, message)

    def restore_revision(self, pid: str, rid: str, expected_head: str) -> dict:
        old = self.store.get_revision(rid)
        if old["project_id"] != pid:
            raise InvalidInput("revision belongs to another project")
        return self.save_revision(pid, expected_head, old["graph"], old["layout"], f"Restored revision {old['seq']}")

    def diff(self, rid_from: str, rid_to: str) -> dict:
        a, b = self.store.get_revision(rid_from), self.store.get_revision(rid_to)
        if a["project_id"] != b["project_id"]:
            raise InvalidInput("revisions belong to different projects")
        return diff.diff_revisions(a, b)

    # ---- analyses -----------------------------------------------------------
    def validation_engine_digest(self, catalog_digest: str | None = None) -> str:
        return digest({"rules": validation.rules_digest(), "catalog": catalog_digest or self.catalog.digest})

    def validate_draft(self, graph_doc) -> dict:
        graph = parse_graph(graph_doc, self.catalog)
        result = validation.validate(graph, self.catalog)
        result["draft"] = True
        return result

    def validate_revision(self, rid: str) -> dict:
        rev = self.store.get_revision(rid)
        engine = self.validation_engine_digest(rev["catalog_digest"])
        existing = self.store.find_analysis(rid, "validation", rev["semantic_hash"], engine)
        if existing:
            return existing
        result = validation.validate(self.graph_of(rev), self.catalog_of(rev))
        status = "BLOCKED" if result["summary"]["blockers"] else "OK"
        return self.store.add_analysis(rid, "validation", rev["semantic_hash"], engine, status, result)

    def run_scenarios(self, rid: str) -> dict:
        rev = self.store.get_revision(rid)
        engine = digest({"scenarios": SCENARIO_ENGINE, "catalog": rev["catalog_digest"]})
        existing = self.store.find_analysis(rid, "scenarios", rev["semantic_hash"], engine)
        if existing:
            return existing
        result = scenarios.run_all(self.graph_of(rev), self.catalog_of(rev))
        return self.store.add_analysis(rid, "scenarios", rev["semantic_hash"], engine, "OK", result)

    def estimate_cost(self, rid: str, assumptions_doc, rate_card_doc=None) -> dict:
        rev = self.store.get_revision(rid)
        card = cost.parse_rate_card(rate_card_doc if rate_card_doc is not None else default_rate_card())
        assumptions = cost.parse_assumptions(assumptions_doc)
        input_digest = digest({"graph": rev["semantic_hash"], "assumptions": assumptions["digest"], "rates": card["digest"]})
        engine = digest({"cost": COST_ENGINE, "catalog": rev["catalog_digest"]})
        existing = self.store.find_analysis(rid, "cost", input_digest, engine)
        if existing:
            return existing
        result = cost.estimate(self.graph_of(rev), self.catalog_of(rev), assumptions, card)
        result["rate_card_age"] = rate_card_age(card)
        return self.store.add_analysis(rid, "cost", input_digest, engine, "COMPLETE" if result["complete"] else "INCOMPLETE", result)

    # ---- export -------------------------------------------------------------
    def export(self, rid: str, analysis_id: str) -> dict:
        rev = self.store.get_revision(rid)
        analysis = self.store.get_analysis(analysis_id)
        if analysis["kind"] != "validation" or analysis["revision_id"] != rid:
            raise ExportBlocked("export blocked", ["the analysis must be a validation of this exact revision"])
        if analysis["engine_digest"] != self.validation_engine_digest(rev["catalog_digest"]):
            raise ExportBlocked("export blocked", ["validation is stale: rules or catalog changed since it ran"])
        built = compiler.compile_module(self.graph_of(rev), self.catalog_of(rev), analysis["result"])
        data = compiler.bundle_zip(built["files"])
        return self.store.add_artifact(rid, analysis_id, "network-module", data, built["manifest"])

    def validate_artifact(self, art_id: str) -> dict:
        data = self.store.artifact_bytes(art_id)
        result = worker.validate_bundle(data)
        return self.store.set_artifact_validation(art_id, result)

    # ---- reports ------------------------------------------------------------
    def report_html(self, rid: str) -> str:
        rev = self.store.get_revision(rid)
        project = self.store.get_project(rev["project_id"])
        val = self.validate_revision(rid)
        scen = None
        try:
            scen = self.run_scenarios(rid)
        except InvalidInput:
            scen = None
        return report.render_html(project, rev, self.graph_of(rev), self.catalog_of(rev), val, scen, self.store.list_notes(rid))

    def ensure_head(self, pid: str, rid: str) -> None:
        if self.store.get_project(pid)["head_revision"] != rid:
            raise Conflict("not the head revision", code="revision_conflict")

    # ---- 1.0 additions ------------------------------------------------------
    def catalog_drift(self, pid: str) -> dict:
        """Preview what moving the head revision to the current catalog would change."""
        project = self.store.get_project(pid)
        head = self.store.get_revision(project["head_revision"])
        if head["catalog_digest"] == self.catalog.digest:
            return {"drift": False, "pinned": head["catalog_digest"], "current": self.catalog.digest}
        before = self.validate_revision(head["id"])["result"]
        try:
            after_graph = parse_graph(head["graph"], self.catalog)
        except InvalidInput as exc:
            return {"drift": True, "pinned": head["catalog_digest"], "current": self.catalog.digest,
                    "migratable": False, "reason": str(exc)}
        after = validation.validate(after_graph, self.catalog)

        def keyset(res):
            return {(f["rule"], tuple(f["nodes"]), f["status"]) for f in res["findings"]}

        added = sorted(keyset(after) - keyset(before))
        removed = sorted(keyset(before) - keyset(after))
        return {"drift": True, "pinned": head["catalog_digest"], "current": self.catalog.digest, "migratable": True,
                "findings_added": [{"rule": r, "nodes": list(s), "status": st} for r, s, st in added],
                "findings_removed": [{"rule": r, "nodes": list(s), "status": st} for r, s, st in removed],
                "blockers_before": before["summary"]["blockers"], "blockers_after": after["summary"]["blockers"]}

    def migrate_catalog(self, pid: str, expected_head: str) -> dict:
        head = self.store.get_revision(expected_head)
        if head["project_id"] != pid:
            raise InvalidInput("revision belongs to another project")
        if head["catalog_digest"] == self.catalog.digest:
            raise Conflict("revision already uses the current catalog", code="no_drift")
        return self.save_revision(pid, expected_head, head["graph"], head["layout"],
                                  f"Moved to catalog {self.catalog.digest[:12]}")

    def tidy_layout(self, graph_doc) -> dict:
        graph = parse_graph(graph_doc, self.catalog)
        return layout.auto_layout(graph)

    def suggest_cidr(self, graph_doc, container_id: str | None, prefix_length: int, outer: str | None = None) -> dict:
        """Suggest free CIDR blocks inside a network (or an explicit outer block)."""
        graph = parse_graph(graph_doc, self.catalog)
        if not isinstance(prefix_length, int) or not 8 <= prefix_length <= 30:
            raise InvalidInput("prefix length must be 8-30", path="prefix_length")
        used: list[str] = []
        if container_id is not None:
            node = graph.nodes.get(container_id)
            if node is None:
                raise NotFound("no such node in the draft")
            outer = None
            for prop in ("cidr", "address_space"):
                if isinstance(node.properties.get(prop), str):
                    outer = node.properties[prop]
            if outer is None:
                raise InvalidInput("that node has no address space to carve from", path="container_id")
            for child in graph.children.get(container_id, ()):
                cprops = graph.nodes[child].properties
                for prop in ("cidr", "address_prefix", "ip_cidr_range"):
                    if isinstance(cprops.get(prop), str):
                        used.append(cprops[prop])
        if outer is None:
            raise InvalidInput("give a container node or an outer block", path="outer")
        parsed_outer = netmath.parse_prefix(outer)
        if parsed_outer.prefix is None:
            raise InvalidInput(f"outer block {outer!r} is not a valid IPv4 CIDR ({parsed_outer.error})", path="outer")
        used_prefixes = [p.prefix for p in (netmath.parse_prefix(u) for u in used) if p.prefix is not None]
        nxt = netmath.next_free(parsed_outer.prefix, used_prefixes, prefix_length)
        free = netmath.free_blocks(parsed_outer.prefix, used_prefixes, limit=16)
        return {"outer": parsed_outer.prefix.text, "used": sorted(used), "next": nxt.text if nxt else None,
                "free": [b.text for b in free], "addresses": None if nxt is None else 2 ** (32 - prefix_length)}

    def run_sweep(self, rid: str) -> dict:
        rev = self.store.get_revision(rid)
        engine = digest({"sweep": SCENARIO_ENGINE, "catalog": rev["catalog_digest"]})
        existing = self.store.find_analysis(rid, "sweep", rev["semantic_hash"], engine)
        if existing:
            return existing
        result = scenarios.sweep(self.graph_of(rev), self.catalog_of(rev))
        return self.store.add_analysis(rid, "sweep", rev["semantic_hash"], engine,
                                       "SPOF" if result["single_points_of_failure"] else "OK", result)

    def compare_cost(self, rid_a: str, rid_b: str, assumptions_doc, rate_card_doc=None) -> dict:
        a = self.estimate_cost(rid_a, assumptions_doc, rate_card_doc)
        b = self.estimate_cost(rid_b, assumptions_doc, rate_card_doc)
        out = cost.compare(a["result"], b["result"])
        out["a"] = {"revision": rid_a, "known_subtotal": a["result"]["known_subtotal"], "status": a["status"]}
        out["b"] = {"revision": rid_b, "known_subtotal": b["result"]["known_subtotal"], "status": b["status"]}
        return out

    def export_design(self, rid: str) -> dict:
        rev = self.store.get_revision(rid)
        return interchange.export_design(self.store.get_project(rev["project_id"]), rev, rev["catalog_digest"])

    def import_design(self, data) -> dict:
        parsed = interchange.parse_design(data, self.catalog)
        graph = parse_graph(parsed["graph"], self.catalog)
        return self.store.create_project(parsed["title"], parsed["graph"], parsed["layout"], graph.semantic_hash(),
                                         layout_hash(parsed["layout"]), self.catalog.digest, "Imported design")

    def report_markdown(self, rid: str) -> str:
        rev = self.store.get_revision(rid)
        project = self.store.get_project(rev["project_id"])
        scen = self.run_scenarios(rid)
        return report.render_markdown(project, rev, self.graph_of(rev), self.catalog_of(rev),
                                      self.validate_revision(rid), scen, self.store.list_notes(rid))

    def report_svg(self, rid: str) -> str:
        rev = self.store.get_revision(rid)
        val = self.validate_revision(rid)["result"]
        return report.render_svg(self.graph_of(rev), self.catalog_of(rev), rev["layout"], report.worst_status_by_node(val))

    def report_bundle(self, rid: str, checkpoint=None) -> bytes:
        cp = checkpoint or (lambda *_: None)
        rev = self.store.get_revision(rid)
        val = self.validate_revision(rid)
        cp(30, "validated")
        html = self.report_html(rid)
        cp(55, "rendered HTML")
        md = self.report_markdown(rid)
        svg = self.report_svg(rid)
        cp(80, "rendered Markdown and SVG")
        identity = {"revision": rid, "semantic_hash": rev["semantic_hash"], "catalog_digest": rev["catalog_digest"],
                    "rules_digest": val["result"]["rules_digest"], "architekt": __version__}
        return interchange.build_bundle({
            "report.html": html, "report.md": md, "diagram.svg": svg,
            "design.json": pretty_dumps(self.export_design(rid)),
            "validation.json": pretty_dumps(val["result"]),
        }, identity)

    def rules(self) -> list[dict]:
        return validation.rules_metadata()

    def doctor(self) -> dict:
        h = self.store.health()
        rec = self.store.recover()
        problems = []
        if h["integrity"] != "ok":
            problems.append("database integrity check failed")
        if h["disk_free_mb"] < 200:
            problems.append("less than 200 MB of free disk space")
        missing = [d for d in set(self._revision_catalogs()) if self.store.get_catalog_body(d) is None]
        if missing:
            problems.append(f"{len(missing)} catalog digest(s) referenced by revisions are not stored")
        return {"ok": not problems, "problems": problems, "health": h, "recovery": rec,
                "catalog": {"current": self.catalog.digest, "versions": self.catalog.versions,
                            "stored": len(self.store.list_catalogs())},
                "version": __version__}

    def _revision_catalogs(self) -> list[str]:
        with self.store.conn() as con:
            return [r[0] for r in con.execute("SELECT DISTINCT catalog_digest FROM revisions")]

    # ---- jobs ---------------------------------------------------------------
    def submit_job(self, kind: str, params: dict, idempotency_key: str | None = None) -> tuple[dict, bool]:
        from .jobs import KINDS
        if kind not in KINDS:
            raise InvalidInput(f"unknown job kind {kind!r}; expected one of {', '.join(KINDS)}", path="kind")
        if kind in ("export", "sweep", "bundle"):
            rev = self.store.get_revision(params.get("revision_id", ""))
            input_digest = digest({"kind": kind, "graph": rev["semantic_hash"], "revision": rev["id"]})
        else:
            art = self.store.get_artifact(params.get("artifact_id", ""))
            input_digest = digest({"kind": kind, "artifact": art["content_sha256"]})
        return self.store.create_job(kind, input_digest, params, idempotency_key)

    def _job_export(self, params: dict, cp) -> dict:
        rid = params["revision_id"]
        val = self.validate_revision(rid)
        cp(25, "validated")
        if val["status"] == "BLOCKED":
            raise ExportBlocked("export blocked", val["result"]["export"]["reasons"] or ["validation has blockers"])
        cp(40, "compiling")
        art = self.export(rid, val["id"])
        cp(70, "checking module structure")
        art = self.validate_artifact(art["id"])
        return {"artifact_id": art["id"], "sha256": art["content_sha256"], "validation": art.get("validation")}

    def _job_sweep(self, params: dict, cp) -> dict:
        res = self.run_sweep(params["revision_id"])
        cp(90, "sweep finished")
        return {"analysis_id": res["id"], "single_points_of_failure": len(res["result"]["single_points_of_failure"])}

    def _job_bundle(self, params: dict, cp) -> dict:
        rid = params["revision_id"]
        data = self.report_bundle(rid, cp)
        bundles = self.store.data_dir / "bundles"
        bundles.mkdir(exist_ok=True)
        import hashlib
        sha = hashlib.sha256(data).hexdigest()
        path = bundles / f"{sha}.zip"
        if not path.exists():
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        return {"bundle_sha256": sha, "bytes": len(data)}

    def bundle_bytes(self, sha: str) -> bytes:
        if not (len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
            raise InvalidInput("bundle id must be a SHA-256 hex digest")
        path = self.store.data_dir / "bundles" / f"{sha}.zip"
        if not path.exists():
            raise NotFound("bundle not found")
        return path.read_bytes()

    def _job_validate_artifact(self, params: dict, cp) -> dict:
        art = self.validate_artifact(params["artifact_id"])
        return {"artifact_id": art["id"], "validation": art.get("validation")}


def rate_card_age(card: dict, today: date | None = None) -> dict:
    today = today or date.today()
    try:
        eff = date.fromisoformat(card.get("effective_at", ""))
    except ValueError:
        return {"days": None, "stale": True, "note": "rate card has no readable effective date"}
    days = (today - eff).days
    stale = days > RATE_CARD_MAX_AGE_DAYS
    return {"days": days, "stale": stale,
            "note": f"rate card is {days} days old" + (f"; older than {RATE_CARD_MAX_AGE_DAYS} days, refresh it" if stale else "")}
