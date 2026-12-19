import re

import pytest
from fastapi.testclient import TestClient

from architekt.api import create_app


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path / "data"), base_url="http://127.0.0.1:8750")


@pytest.fixture
def csrf(client):
    page = client.get("/")
    assert page.status_code == 200
    return {"X-CSRF-Token": re.search(r'csrf-token" content="([^"]+)', page.text).group(1)}


def test_api_needs_session_cookie(tmp_path):
    c = TestClient(create_app(tmp_path / "d"), base_url="http://127.0.0.1:8750")
    assert c.get("/v1/projects").status_code in (401, 403)


def test_mutation_needs_csrf(client, csrf):
    r = client.post("/v1/projects", json={"title": "x", "template": "aws-private-network"})
    assert r.status_code == 403
    assert client.post("/v1/projects", json={"title": "x", "template": "aws-private-network"}, headers=csrf).status_code == 201


def test_foreign_host_and_origin_rejected(client, csrf):
    assert client.get("/healthz", headers={"Host": "evil.example"}).status_code in (400, 403)
    r = client.post("/v1/projects", json={"title": "x"}, headers={**csrf, "Origin": "http://evil.example"})
    assert r.status_code == 403


def test_static_allowlist(client):
    page = client.get("/").text
    asset = re.search(r'src="/static/(assets/[^"]+\.js)"', page).group(1)
    r = client.get(f"/static/{asset}")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert "immutable" in r.headers["cache-control"]
    assert client.get("/static/..%2fapi.py").status_code == 404
    assert client.get("/static/assets/../../api.py").status_code == 404


def test_full_flow(client, csrf):
    p = client.post("/v1/projects", json={"title": "x", "template": "aws-private-network"}, headers=csrf).json()
    view = client.get(f"/v1/projects/{p['id']}").json()
    rid = view["head"]["id"]
    bad = client.post("/v1/validate-draft", json={"graph": {"nodes": "nope"}}, headers=csrf)
    assert bad.status_code == 422 and "error" in bad.json()
    val = client.post(f"/v1/revisions/{rid}/analyses", json={"kind": "validation"}, headers=csrf).json()
    art = client.post(f"/v1/revisions/{rid}/exports", json={"analysis_id": val["id"]}, headers=csrf)
    assert art.status_code == 201
    dl = client.get(f"/v1/artifacts/{art.json()['id']}/download")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    stale = client.post(f"/v1/projects/{p['id']}/revisions",
                        json={"expected_head": "00000000-0000-4000-8000-000000000000", "graph": view["head"]["graph"],
                              "layout": view["head"]["layout"]}, headers=csrf)
    assert stale.status_code == 409


def test_duplicate_json_keys_rejected(client, csrf):
    r = client.post("/v1/projects", content=b'{"title": "a", "title": "b"}',
                    headers={**csrf, "Content-Type": "application/json"})
    assert r.status_code == 422
