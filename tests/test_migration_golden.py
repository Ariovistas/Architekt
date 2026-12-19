"""Store schema migration, and golden validation summaries for every template and sample."""
import json
import sqlite3
from pathlib import Path

import pytest

from architekt.errors import InvalidInput
from architekt.service import Studio
from architekt.store import SCHEMA_VERSION, Store
from architekt.templates import list_templates

ROOT = Path(__file__).resolve().parents[1]


def _set_schema(data_dir, value):
    con = sqlite3.connect(Path(data_dir) / "architekt.sqlite3")
    con.execute("UPDATE meta SET value=? WHERE key='schema_version'", (value,))
    con.commit()
    con.close()


def test_schema_1_store_is_backed_up_then_upgraded(tmp_path):
    data = tmp_path / "data"
    s = Studio(data)
    p = s.create_project("old", "aws-private-network")
    _set_schema(data, "1")
    store = Store(data)
    assert store.migration_backup and Path(store.migration_backup).exists()
    backup = sqlite3.connect(store.migration_backup)
    assert backup.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "1"
    backup.close()
    assert store.health()["schema_version"] == SCHEMA_VERSION
    assert Studio(data).store.get_revision(p["head_revision"])["semantic_hash"]


def test_unknown_future_schema_is_refused(tmp_path):
    data = tmp_path / "data"
    Studio(data)
    _set_schema(data, "99")
    with pytest.raises(InvalidInput):
        Store(data)


def test_reopening_current_schema_takes_no_backup(tmp_path):
    data = tmp_path / "data"
    Studio(data)
    assert Store(data).migration_backup is None
    assert not (data / "migration-backups").exists()


# Golden summaries: (findings, blockers) per template. A change here means a rule or template
# changed behaviour; update deliberately and mention it in CHANGELOG.md.
GOLDEN = {
    "aws-private-network": 0,
    "aws-three-tier": 0,
    "azure-app-data": 0,
    "azure-private-network": 0,
    "conceptual-redundant-service": 0,
    "conceptual-resilient-service": 0,
    "gcp-multi-region": 0,
    "gcp-private-network": 0,
}


@pytest.fixture(scope="module")
def studio(tmp_path_factory):
    return Studio(tmp_path_factory.mktemp("golden") / "data")


@pytest.mark.parametrize("template", sorted(GOLDEN))
def test_templates_have_no_blockers_and_stable_hashes(studio, template):
    p1 = studio.create_project("a", template)
    p2 = studio.create_project("b", template)
    r1 = studio.validate_revision(p1["head_revision"])
    r2 = studio.validate_revision(p2["head_revision"])
    assert r1["result"]["summary"]["blockers"] == GOLDEN[template]
    assert r1["result"]["summary"] == r2["result"]["summary"]
    assert r1["result"]["rules_digest"] == r2["result"]["rules_digest"]


def test_template_list_matches_golden():
    assert sorted(t["id"] for t in list_templates()) == sorted(GOLDEN)


def test_needs_review_sample_findings_are_exact(studio):
    raw = (ROOT / "samples" / "designs" / "needs-review.design.json").read_bytes()
    p = studio.import_design(raw)
    res = studio.validate_revision(p["head_revision"])["result"]
    failing = sorted({f["rule"] for f in res["findings"] if f["status"] == "FAIL"})
    assert failing == ["NET-003", "SEC-002", "SEC-008", "SEC-009"]
    assert res["summary"]["blockers"] == 2


def test_sample_designs_match_templates():
    for path in sorted((ROOT / "samples" / "designs").glob("*.design.json")):
        doc = json.loads(path.read_text())
        assert doc["format"] == "architekt.design/v1", path.name
        assert "revision" not in doc or doc["revision"] in (None, {}), path.name
