"""Design interchange, report bundles, layout and report rendering, including hostile input."""
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile

import pytest

from architekt import interchange, layout, report, worker
from architekt.errors import InvalidInput
from architekt.graph import parse_graph
from architekt.service import Studio
from conftest import template_graph

HOSTILE = '<script>alert(1)</script> | **bold** [x](javascript:1) `code` # head'


@pytest.fixture
def studio(tmp_path):
    return Studio(tmp_path / "data")


def project_with(studio, template="aws-three-tier", title="Bundle test", rename=None):
    g = template_graph(template)
    if rename:
        g["nodes"][0]["name"] = rename
    p = studio.create_project(title, graph_doc=g)
    return p, p["head_revision"]


# ---- design documents -------------------------------------------------------------

def test_export_design_shape(studio):
    _, rid = project_with(studio)
    d = studio.export_design(rid)
    assert d["format"] == interchange.FORMAT and set(d) == {"format", "title", "revision", "graph", "layout"}
    assert d["revision"]["semantic_hash"] == studio.store.get_revision(rid)["semantic_hash"]


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d.update(format="other/v1"), "format"),
    (lambda d: d.update(extra=1), "unexpected"),
    (lambda d: d.update(title=""), "title"),
    (lambda d: d.update(title="x" * 121), "title"),
    (lambda d: d.update(graph=[]), "graph"),
    (lambda d: d["graph"]["nodes"][0].pop("name"), "name"),
    (lambda d: d["graph"]["nodes"].append(dict(d["graph"]["nodes"][0])), "duplicate"),
])
def test_parse_design_rejects_bad_documents(studio, mutate, message):
    _, rid = project_with(studio)
    d = json.loads(json.dumps(studio.export_design(rid)))
    mutate(d)
    with pytest.raises(InvalidInput) as e:
        interchange.parse_design(json.dumps(d).encode(), studio.catalog)
    assert message in str(e.value).lower() or message == ""


def test_parse_design_rejects_duplicate_keys_and_huge_documents(studio):
    with pytest.raises(InvalidInput):
        interchange.parse_design(b'{"format": "architekt.design/v1", "format": "x"}', studio.catalog)
    with pytest.raises(InvalidInput) as e:
        interchange.parse_design(b" " * (interchange.MAX_IMPORT_BYTES + 1), studio.catalog)
    assert e.value.code == "too_large"


def test_import_remaps_ids_but_keeps_layout(studio):
    _, rid = project_with(studio)
    d = studio.export_design(rid)
    parsed = interchange.parse_design(json.dumps(d), studio.catalog)
    old_ids = {n["id"] for n in d["graph"]["nodes"]}
    new_ids = {n["id"] for n in parsed["graph"]["nodes"]}
    assert old_ids.isdisjoint(new_ids)
    assert set(parsed["layout"]["positions"]) <= new_ids
    assert len(parsed["layout"]["positions"]) == len(d["layout"]["positions"])
    assert parsed["source_hash"] == d["revision"]["semantic_hash"]


# ---- report bundles --------------------------------------------------------------------

def test_bundle_is_deterministic_and_verifies(studio):
    _, rid = project_with(studio)
    a, b = studio.report_bundle(rid), studio.report_bundle(rid)
    assert a == b
    res = interchange.verify_bundle(a)
    assert res["ok"] and res["identity"]["revision"] == rid
    assert set(res["files"]) == set(interchange.BUNDLE_FILES)


def _rezip(data, edit):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(out, "w") as zout:
        members = {i.filename: zin.read(i.filename) for i in zin.infolist()}
        for name, body in edit(members).items():
            zout.writestr(name, body)
    return out.getvalue()


@pytest.mark.parametrize("edit, problem", [
    (lambda m: {**m, "report.md": m["report.md"] + b"x"}, "does not match"),
    (lambda m: {k: v for k, v in m.items() if k != "diagram.svg"}, "missing"),
    (lambda m: {**m, "extra.txt": b"hi"}, "not listed"),
    (lambda m: {k: v for k, v in m.items() if k != "manifest.json"}, "manifest.json is missing"),
    (lambda m: {**m, "manifest.json": b"{not json"}, "manifest"),
    (lambda m: {**m, "../evil.txt": b"x"}, "unsafe"),
])
def test_tampered_bundles_are_reported(studio, edit, problem):
    _, rid = project_with(studio)
    res = interchange.verify_bundle(_rezip(studio.report_bundle(rid), edit))
    assert not res["ok"] and any(problem in p for p in res["problems"]), res


@pytest.mark.parametrize("blob", [b"", b"PK\x03\x04garbage", b"not a zip at all", os.urandom(512)])
def test_verify_bundle_never_raises(blob):
    res = interchange.verify_bundle(blob)
    assert res["ok"] is False and res["problems"]


def test_bundle_with_swapped_design_is_rejected(studio):
    _, rid_a = project_with(studio, "aws-three-tier", "A")
    _, rid_b = project_with(studio, "gcp-private-network", "B")
    design_b = interchange.pretty_dumps(studio.export_design(rid_b)).encode() if hasattr(interchange, "pretty_dumps") else None
    if design_b is None:
        from architekt.canonical import pretty_dumps
        design_b = pretty_dumps(studio.export_design(rid_b)).encode()
    import hashlib

    def swap(m):
        manifest = json.loads(m["manifest.json"])
        manifest["files"]["design.json"]["sha256"] = hashlib.sha256(design_b).hexdigest()
        return {**m, "design.json": design_b, "manifest.json": json.dumps(manifest).encode()}

    res = interchange.verify_bundle(_rezip(studio.report_bundle(rid_a), swap))
    assert not res["ok"] and any("identity" in p for p in res["problems"])


# ---- layout -----------------------------------------------------------------------------

@pytest.mark.parametrize("template", ["aws-three-tier", "azure-app-data", "gcp-multi-region", "conceptual-resilient-service"])
def test_auto_layout_is_deterministic_and_nests_children(catalog, template):
    g = parse_graph(template_graph(template), catalog)
    a, b = layout.auto_layout(g), layout.auto_layout(g)
    assert a == b
    pos, sizes = a["positions"], a["sizes"]
    assert set(pos) == set(g.nodes)
    for child, parent in g.parent.items():
        if parent is None:
            continue
        px, py = pos[parent]["x"], pos[parent]["y"]
        cx, cy = pos[child]["x"], pos[child]["y"]
        assert px <= cx < px + sizes[parent]["w"] and py <= cy < py + sizes[parent]["h"]


def test_auto_layout_ignores_input_order(catalog):
    doc = template_graph("aws-three-tier")
    rev = json.loads(json.dumps(doc))
    rev["nodes"].reverse()
    rev["edges"].reverse()
    assert layout.auto_layout(parse_graph(doc, catalog)) == layout.auto_layout(parse_graph(rev, catalog))


def test_tidy_returns_positions_only(catalog):
    out = layout.tidy(parse_graph(template_graph("aws-private-network"), catalog))
    assert set(out) == {"positions"}


# ---- report rendering -------------------------------------------------------------------

def test_markdown_escapes_user_text():
    out = report._md(HOSTILE + "\n\nnew line")
    # Every Markdown/HTML control character is backslash-escaped and newlines are folded.
    assert re.search(r"(?<!\\)[`*_\[\]<>|#]", out) is None
    assert "\n" not in out and out.endswith("new line")


def test_reports_neutralise_hostile_names(studio):
    _, rid = project_with(studio, rename="<img src=x onerror=alert(1)>")
    html = studio.report_html(rid)
    svg = studio.report_svg(rid)
    md = studio.report_markdown(rid)
    assert "<img src=x" not in html and "&lt;img" in html
    assert "<img" not in svg and "<script" not in svg
    assert "<img" not in md


def test_svg_marks_failing_nodes(studio):
    g = template_graph("aws-private-network")
    subs = [n for n in g["nodes"] if n["kind"] == "aws.subnet"]
    subs[1]["properties"]["cidr"] = subs[0]["properties"]["cidr"]
    p = studio.create_project("overlap", graph_doc=g)
    svg = studio.report_svg(p["head_revision"])
    assert report.STATUS_COLOR["FAIL"] in svg


# ---- worker sandbox -------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_run_bounded_kills_the_whole_process_group(tmp_path):
    marker = tmp_path / "grandchild-alive"
    grandchild = tmp_path / "grandchild.py"
    grandchild.write_text(f"import pathlib, time\ntime.sleep(2)\npathlib.Path({str(marker)!r}).write_text('x')\n")
    script = tmp_path / "slow.py"
    script.write_text(f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, {str(grandchild)!r}])\ntime.sleep(30)\n")
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        worker.run_bounded([sys.executable, str(script)], str(tmp_path), dict(os.environ), timeout=0.5)
    assert time.monotonic() - started < 10
    time.sleep(2.5)
    assert not marker.exists(), "grandchild outlived the timeout"


def test_timeout_setting_is_clamped(monkeypatch):
    monkeypatch.setenv("ARCHITEKT_TOFU_TIMEOUT", "0.01")
    assert worker.timeout_seconds() == 1.0
    monkeypatch.setenv("ARCHITEKT_TOFU_TIMEOUT", "99999")
    assert worker.timeout_seconds() == 600.0
    monkeypatch.setenv("ARCHITEKT_TOFU_TIMEOUT", "soon")
    assert worker.timeout_seconds() == float(worker.TIMEOUT_SECONDS)


def test_fake_tofu_binary_is_used_and_timed_out(tmp_path, monkeypatch, studio):
    _, rid = project_with(studio, "aws-private-network")
    val = studio.validate_revision(rid)
    art = studio.export(rid, val["id"])
    data = studio.store.artifact_bytes(art["id"])
    fake = tmp_path / "tofu"
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(0o755)
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setenv("ARCHITEKT_TOFU", str(fake))
    monkeypatch.setenv("ARCHITEKT_PROVIDER_MIRROR", str(mirror))
    monkeypatch.setenv("ARCHITEKT_TOFU_TIMEOUT", "1")
    started = time.monotonic()
    res = worker.validate_bundle(data)
    assert time.monotonic() - started < 15
    assert res["structure"]["status"] == "STRUCTURE_VALID"
    assert res["schema"]["status"] == "TOOL_ERROR" and "timed out" in res["schema"]["reason"]
