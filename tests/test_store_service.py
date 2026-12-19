import copy

import pytest

from architekt.errors import Conflict, ExportBlocked
from architekt.service import Studio
from architekt.store import verify_backup
from architekt.templates import load_template, remap_ids
from conftest import by_name


@pytest.fixture
def studio(tmp_path):
    return Studio(tmp_path / "data")


def head(studio, pid):
    return studio.store.get_revision(studio.store.get_project(pid)["head_revision"])


def test_cas_conflict_keeps_both_safe(studio):
    p = studio.create_project("t", "aws-private-network")
    h = head(studio, p["id"])
    studio.save_revision(p["id"], h["id"], h["graph"], h["layout"], "first")
    with pytest.raises(Conflict):
        studio.save_revision(p["id"], h["id"], h["graph"], h["layout"], "stale tab")
    assert len(studio.store.list_revisions(p["id"])) == 2


def test_layout_only_change_has_empty_semantic_diff(studio):
    p = studio.create_project("t", "aws-private-network")
    h = head(studio, p["id"])
    layout = copy.deepcopy(h["layout"])
    first = next(iter(layout["positions"]))
    layout["positions"][first]["x"] += 300
    r2 = studio.save_revision(p["id"], h["id"], h["graph"], layout, "move")
    d = studio.diff(h["id"], r2["id"])
    assert d["semantic_empty"] and len(d["layout"]["moved"]) == 1
    assert r2["semantic_hash"] == h["semantic_hash"]


def test_restore_creates_new_revision(studio):
    p = studio.create_project("t", "aws-private-network")
    h = head(studio, p["id"])
    g = copy.deepcopy(h["graph"])
    by_name(g, "app-a")["properties"]["cidr"] = "10.20.5.0/24"
    r2 = studio.save_revision(p["id"], h["id"], g, h["layout"], "change")
    r3 = studio.restore_revision(p["id"], h["id"], r2["id"])
    assert r3["seq"] == 3 and r3["semantic_hash"] == h["semantic_hash"]


def test_template_clone_gets_fresh_ids():
    tpl = load_template("aws-private-network")
    g1, _ = remap_ids(tpl["graph"], tpl["layout"])
    g2, _ = remap_ids(tpl["graph"], tpl["layout"])
    ids1 = {n["id"] for n in g1["nodes"]} | {e["id"] for e in g1["edges"]}
    ids2 = {n["id"] for n in g2["nodes"]} | {e["id"] for e in g2["edges"]}
    assert not ids1 & ids2


def test_export_requires_validation_of_that_revision(studio):
    p = studio.create_project("t", "aws-private-network")
    h = head(studio, p["id"])
    val = studio.validate_revision(h["id"])
    r2 = studio.save_revision(p["id"], h["id"], h["graph"], h["layout"], "again")
    with pytest.raises(ExportBlocked):
        studio.export(r2["id"], val["id"])
    art = studio.export(h["id"], val["id"])
    assert studio.validate_artifact(art["id"])["validation"]["structure"]["status"] == "STRUCTURE_VALID"


def test_validation_is_idempotent(studio):
    p = studio.create_project("t", "aws-private-network")
    rid = p["head_revision"]
    assert studio.validate_revision(rid)["id"] == studio.validate_revision(rid)["id"]


def test_delete_needs_exact_title(studio):
    p = studio.create_project("Keep me", "aws-private-network")
    with pytest.raises(Conflict):
        studio.store.delete_project(p["id"], "keep me")
    studio.store.delete_project(p["id"], "Keep me")
    assert studio.store.list_projects() == []
    with studio.store.conn() as con:
        assert con.execute("SELECT COUNT(*) FROM revisions").fetchone()[0] == 0


def test_backup_and_verify(studio, tmp_path):
    p = studio.create_project("t", "aws-private-network")
    val = studio.validate_revision(p["head_revision"])
    studio.export(p["head_revision"], val["id"])
    dest = tmp_path / "backup"
    studio.store.backup(dest)
    assert verify_backup(dest)["ok"]
    (dest / "architekt.sqlite3").write_bytes(b"tampered")
    assert not verify_backup(dest)["ok"]


def test_report_escapes_names(studio):
    p = studio.create_project("t", "aws-private-network")
    h = head(studio, p["id"])
    g = copy.deepcopy(h["graph"])
    by_name(g, "app-a")["name"] = "<script>alert(1)</script>"
    r2 = studio.save_revision(p["id"], h["id"], g, h["layout"], "xss")
    html = studio.report_html(r2["id"])
    assert "<script>alert" not in html and "&lt;script&gt;" in html
