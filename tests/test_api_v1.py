"""End-to-end tests for the 1.0 HTTP surface: rules, drift, layout, netplan, sweep,
cost compare, design interchange, reports and background jobs."""
import json
import re
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from architekt.api import create_app

ROOT = Path(__file__).resolve().parents[1]
USAGE = json.loads((ROOT / "samples" / "usage" / "checkout-month.json").read_text())


@pytest.fixture
def client(tmp_path):
    # The context manager runs the lifespan, which starts the background job runner.
    with TestClient(create_app(tmp_path / "data"), base_url="http://127.0.0.1:8750") as c:
        yield c


@pytest.fixture
def h(client):
    page = client.get("/")
    return {"X-CSRF-Token": re.search(r'csrf-token" content="([^"]+)', page.text).group(1)}


def make(client, h, template, title="t"):
    p = client.post("/v1/projects", json={"title": title, "template": template}, headers=h)
    assert p.status_code == 201, p.text
    view = client.get(f"/v1/projects/{p.json()['id']}").json()
    return view["project"]["id"] if "project" in view else p.json()["id"], view["head"]


def wait_job(client, jid, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = client.get(f"/v1/jobs/{jid}").json()
        if job["state"] in ("succeeded", "failed", "cancelled", "interrupted"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {jid} did not finish: {job}")


def test_health_and_catalog(client, h):
    assert client.get("/healthz").json()["ok"] is True
    detail = client.get("/v1/health").json()
    assert detail["integrity"] == "ok" and detail["jobs_worker"] is True and detail["schema_version"] == "2"
    cat = client.get("/v1/catalog").json()
    assert "aws.vpc" in json.dumps(cat)
    cats = client.get("/v1/catalogs").json()
    assert len(cats["current"]) == 64


def test_rules_endpoint_lists_all_rules(client, h):
    rules = client.get("/v1/rules").json()["rules"]
    ids = [r["id"] for r in rules]
    assert len(ids) == 28 and len(set(ids)) == 28
    assert all(r["blocks_export"] == (r["severity"] == "blocker") for r in rules)


def test_templates_endpoint(client, h):
    ts = client.get("/v1/templates").json()["templates"]
    assert len(ts) == 8 and {"aws-three-tier", "conceptual-redundant-service"} <= {t["id"] for t in ts}


def test_project_lifecycle(client, h):
    pid, head = make(client, h, "aws-private-network", "Lifecycle")
    dup = client.post(f"/v1/projects/{pid}/duplicate", json={"title": "Twin"}, headers=h)
    assert dup.status_code == 201
    assert client.post(f"/v1/projects/{pid}/archive", json={}, headers=h).status_code == 200
    listed = {p["id"] for p in client.get("/v1/projects").json()["projects"]}
    assert pid not in listed
    archived = {p["id"] for p in client.get("/v1/projects?archived=true").json()["projects"]}
    assert pid in archived
    bad = client.post(f"/v1/projects/{pid}/delete", json={"confirm_title": "nope"}, headers=h)
    assert bad.status_code in (409, 422)
    ok = client.post(f"/v1/projects/{pid}/delete", json={"confirm_title": "Lifecycle"}, headers=h)
    assert ok.status_code == 200
    assert client.get(f"/v1/projects/{pid}").status_code == 404


def test_save_diff_restore_and_notes(client, h):
    pid, head = make(client, h, "aws-private-network")
    g = head["graph"]
    g["nodes"][0]["name"] = g["nodes"][0]["name"] + "-renamed"
    r2 = client.post(f"/v1/projects/{pid}/revisions",
                     json={"expected_head": head["id"], "graph": g, "layout": head["layout"], "message": "rename"}, headers=h)
    assert r2.status_code == 201
    rid2 = r2.json()["id"]
    diff = client.get(f"/v1/revisions/{rid2}/diff", params={"against": head["id"]}).json()
    assert not diff["semantic_empty"]
    assert diff["semantic"]["nodes"]["changed"][0]["changes"][0]["field"] == "name"
    restored = client.post(f"/v1/projects/{pid}/restore", json={"revision_id": head["id"], "expected_head": rid2}, headers=h)
    assert restored.status_code == 201
    assert restored.json()["semantic_hash"] == head["semantic_hash"]
    revs = client.get(f"/v1/projects/{pid}/revisions").json()["revisions"]
    assert len(revs) == 3
    note = client.post(f"/v1/revisions/{rid2}/notes", json={"note": "check the name", "node_id": g["nodes"][0]["id"]}, headers=h)
    assert note.status_code == 201
    assert client.get(f"/v1/revisions/{rid2}/notes").json()["notes"][0]["note"] == "check the name"


def test_analyses_kinds(client, h):
    _, head = make(client, h, "conceptual-redundant-service")
    rid = head["id"]
    val = client.post(f"/v1/revisions/{rid}/analyses", json={"kind": "validation"}, headers=h)
    assert val.status_code == 201 and val.json()["kind"] == "validation"
    sc = client.post(f"/v1/revisions/{rid}/analyses", json={"kind": "scenarios"}, headers=h).json()
    assert sc["kind"] == "scenarios" and isinstance(sc["result"]["results"], list)
    cost = client.post(f"/v1/revisions/{rid}/analyses", json={"kind": "cost", "assumptions": USAGE}, headers=h).json()
    assert cost["kind"] == "cost" and cost["result"]["currency"] == "USD"
    assert client.get(f"/v1/analyses/{cost['id']}").json()["id"] == cost["id"]
    bad = client.post(f"/v1/revisions/{rid}/analyses", json={"kind": "astrology"}, headers=h)
    assert bad.status_code == 422


def test_sweep_endpoint_is_cached(client, h):
    _, head = make(client, h, "conceptual-redundant-service")
    a = client.post(f"/v1/revisions/{head['id']}/sweep", headers=h).json()
    b = client.post(f"/v1/revisions/{head['id']}/sweep", headers=h).json()
    assert a["id"] == b["id"]
    assert "single_points_of_failure" in a["result"]


def test_cost_compare_endpoint(client, h):
    pid, head = make(client, h, "conceptual-redundant-service")
    g = head["graph"]
    g["nodes"][0]["name"] += "-v2"
    r2 = client.post(f"/v1/projects/{pid}/revisions", json={"expected_head": head["id"], "graph": g, "layout": head["layout"]},
                     headers=h).json()
    out = client.post("/v1/cost/compare", json={"a": head["id"], "b": r2["id"], "assumptions": USAGE}, headers=h).json()
    assert out["currency"] == "USD" and "aligned_delta" in out


def test_layout_and_netplan(client, h):
    _, head = make(client, h, "aws-three-tier")
    lay = client.post("/v1/layout", json={"graph": head["graph"]}, headers=h)
    assert lay.status_code == 200
    vpc = next(n for n in head["graph"]["nodes"] if n["kind"] == "aws.vpc")
    sug = client.post("/v1/netplan/suggest", json={"graph": head["graph"], "container_id": vpc["id"], "prefix_length": 24},
                      headers=h).json()
    assert sug["next"] and sug["next"] not in sug["used"] and sug["addresses"] == 256
    bad = client.post("/v1/netplan/suggest", json={"graph": head["graph"], "outer": "10.0.0.0/33", "prefix_length": 24},
                      headers=h)
    assert bad.status_code == 422
    missing = client.post("/v1/netplan/suggest", json={"graph": head["graph"], "prefix_length": 24}, headers=h)
    assert missing.status_code == 422


def test_design_export_import_round_trip(client, h):
    _, head = make(client, h, "gcp-private-network", "Round trip")
    d = client.get(f"/v1/revisions/{head['id']}/design")
    assert d.status_code == 200 and "attachment" in d.headers["content-disposition"]
    imp = client.post("/v1/import", content=d.content, headers={**h, "content-type": "application/json"})
    assert imp.status_code == 201, imp.text
    new_head = client.get(f"/v1/projects/{imp.json()['id']}").json()["head"]
    # Imports get fresh IDs, so compare the design by names and kinds.
    def shape(g):
        return sorted((n["kind"], n["name"]) for n in g["nodes"]), len(g["edges"])
    assert shape(new_head["graph"]) == shape(head["graph"])
    assert {n["id"] for n in new_head["graph"]["nodes"]}.isdisjoint({n["id"] for n in head["graph"]["nodes"]})
    junk = client.post("/v1/import", content=b"{not json", headers={**h, "content-type": "application/json"})
    assert junk.status_code == 422


def test_reports_have_strict_csp(client, h):
    _, head = make(client, h, "aws-three-tier")
    rid = head["id"]
    html = client.get(f"/v1/revisions/{rid}/report")
    assert html.status_code == 200 and "default-src 'none'" in html.headers["content-security-policy"]
    md = client.get(f"/v1/revisions/{rid}/report.md")
    assert md.text.startswith("#") and "markdown" in md.headers["content-type"]
    svg = client.get(f"/v1/revisions/{rid}/diagram.svg")
    assert svg.text.lstrip().startswith("<svg") and "<script" not in svg.text


def test_catalog_drift_none_for_fresh_project(client, h):
    pid, _ = make(client, h, "aws-private-network")
    assert client.get(f"/v1/projects/{pid}/catalog-drift").json()["drift"] is False


def test_export_job_end_to_end(client, h):
    _, head = make(client, h, "aws-private-network")
    sub = client.post("/v1/jobs", json={"kind": "export", "revision_id": head["id"]}, headers={**h, "Idempotency-Key": "k-1"})
    assert sub.status_code == 202 and sub.json()["created"] is True
    again = client.post("/v1/jobs", json={"kind": "export", "revision_id": head["id"]}, headers={**h, "Idempotency-Key": "k-1"})
    assert again.status_code == 200 and again.json()["id"] == sub.json()["id"]
    job = wait_job(client, sub.json()["id"])
    assert job["state"] == "succeeded", job
    assert job["result"]["validation"]["structure"]["status"] == "STRUCTURE_VALID"
    dl = client.get(f"/v1/artifacts/{job['result']['artifact_id']}/download")
    assert dl.content[:2] == b"PK"
    assert any(j["id"] == job["id"] for j in client.get("/v1/jobs").json()["jobs"])


def test_bundle_job_and_download(client, h):
    _, head = make(client, h, "conceptual-resilient-service")
    sub = client.post("/v1/jobs", json={"kind": "bundle", "revision_id": head["id"]}, headers=h).json()
    job = wait_job(client, sub["id"])
    assert job["state"] == "succeeded", job
    sha = job["result"]["bundle_sha256"]
    z = client.get(f"/v1/bundles/{sha}")
    assert z.status_code == 200
    names = zipfile.ZipFile(BytesIO(z.content)).namelist()
    assert any(n.endswith(".md") for n in names) and any(n.endswith(".svg") for n in names)


def test_concept_export_job_fails_cleanly(client, h):
    _, head = make(client, h, "conceptual-redundant-service")
    sub = client.post("/v1/jobs", json={"kind": "export", "revision_id": head["id"]}, headers=h).json()
    job = wait_job(client, sub["id"])
    assert job["state"] == "failed" and job["error_message"]


def test_job_submit_errors(client, h):
    assert client.post("/v1/jobs", json={"kind": "mine-bitcoin"}, headers=h).status_code == 422
    assert client.post("/v1/jobs", json={"kind": "export"}, headers=h).status_code in (404, 422)
    assert client.get("/v1/jobs/00000000-0000-4000-8000-000000000000").status_code == 404
    assert client.post("/v1/jobs/00000000-0000-4000-8000-000000000000/cancel", headers=h).status_code == 404


def test_unknown_bundle_is_404(client, h):
    assert client.get("/v1/bundles/" + "0" * 64).status_code == 404


def test_mutations_without_csrf_are_rejected(client, h):
    for path in ("/v1/jobs", "/v1/layout", "/v1/netplan/suggest", "/v1/cost/compare", "/v1/import"):
        assert client.post(path, json={}).status_code == 403, path
