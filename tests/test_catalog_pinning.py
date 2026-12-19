"""Revisions stay pinned to the catalog they were saved with; drift is previewed before migration."""
import copy
import json
from importlib import resources

import pytest

from architekt.catalog import PROVIDER_FILES, build_catalog
from architekt.errors import CatalogError, Conflict
from architekt.service import Studio


def provider_docs():
    base = resources.files("architekt") / "catalog_data"
    return {p: json.loads((base / f"{p}.json").read_bytes()) for p in PROVIDER_FILES}


def stricter_catalog():
    """A newer AWS catalog where subnets may be at most /23 (so the templates' /24 subnets now fail)."""
    docs = copy.deepcopy(provider_docs())
    docs["aws"]["catalog_version"] = "2027.1.0"
    docs["aws"]["kinds"]["aws.subnet"]["prefix_limits"] = [16, 23]
    return build_catalog(docs)


def renamed_kind_catalog():
    docs = copy.deepcopy(provider_docs())
    docs["aws"]["catalog_version"] = "2027.2.0"
    docs["aws"]["kinds"]["aws.network"] = docs["aws"]["kinds"].pop("aws.vpc")
    for k in docs["aws"]["kinds"].values():
        k["parents"] = ["aws.network" if p == "aws.vpc" else p for p in k.get("parents", [])]
    return build_catalog(docs)


@pytest.fixture
def old(tmp_path):
    s = Studio(tmp_path / "data")
    p = s.create_project("net", "aws-private-network")
    return s, p, tmp_path / "data"


def test_catalog_is_stored_once_per_digest(old):
    s, _, data = old
    Studio(data)
    assert len(s.store.list_catalogs()) == 1


def test_new_catalog_does_not_change_old_revision_results(old):
    s, p, data = old
    before = s.validate_revision(p["head_revision"])["result"]
    s2 = Studio(data, catalog=stricter_catalog())
    after = s2.validate_revision(p["head_revision"])["result"]
    assert before["findings"] == after["findings"] == []
    assert after["catalog_digest"] == before["catalog_digest"] != s2.catalog.digest


def test_drift_preview_lists_new_findings(old):
    s, p, data = old
    s2 = Studio(data, catalog=stricter_catalog())
    d = s2.catalog_drift(p["id"])
    assert d["drift"] and d["migratable"]
    assert {f["rule"] for f in d["findings_added"]} == {"NET-005"}
    assert d["blockers_before"] == 0 and d["blockers_after"] == 2
    assert all(f["nodes"] for f in d["findings_added"])


def test_no_drift_on_current_catalog(old):
    s, p, _ = old
    assert s.catalog_drift(p["id"]) == {"drift": False, "pinned": s.catalog.digest, "current": s.catalog.digest}


def test_migration_creates_new_revision_on_current_catalog(old):
    s, p, data = old
    s2 = Studio(data, catalog=stricter_catalog())
    rev = s2.migrate_catalog(p["id"], p["head_revision"])
    assert rev["catalog_digest"] == s2.catalog.digest and rev["seq"] == 2
    assert s2.validate_revision(rev["id"])["result"]["summary"]["blockers"] == 2
    with pytest.raises(Conflict):
        s2.migrate_catalog(p["id"], rev["id"])


def test_migration_needs_current_head(old):
    s, p, data = old
    s2 = Studio(data, catalog=stricter_catalog())
    s2.migrate_catalog(p["id"], p["head_revision"])
    with pytest.raises(Conflict):
        Studio(data, catalog=renamed_kind_catalog()).migrate_catalog(p["id"], p["head_revision"])


def test_drift_flags_kinds_missing_from_new_catalog(old):
    s, p, data = old
    d = Studio(data, catalog=renamed_kind_catalog()).catalog_drift(p["id"])
    assert d["drift"] and "CAT-001" in {f["rule"] for f in d["findings_added"]}
    assert d["blockers_after"] > d["blockers_before"] == 0


def test_missing_pinned_catalog_is_a_clear_conflict(old):
    s, p, data = old
    with s.store.tx() as con:
        con.execute("DELETE FROM catalogs")
    s2 = Studio(data, catalog=stricter_catalog())
    with pytest.raises(Conflict) as exc:
        s2.validate_revision(p["head_revision"])
    assert exc.value.code == "catalog_missing"
    assert not Studio(data, catalog=stricter_catalog()).doctor()["ok"]


def test_build_catalog_rejects_dangling_reference():
    docs = copy.deepcopy(provider_docs())
    docs["aws"]["kinds"]["aws.subnet"]["parents"] = ["aws.nothing"]
    with pytest.raises(CatalogError):
        build_catalog(docs)


def test_catalog_digest_changes_with_content():
    assert stricter_catalog().digest != build_catalog(provider_docs()).digest
    assert build_catalog(provider_docs()).digest == build_catalog(provider_docs()).digest
