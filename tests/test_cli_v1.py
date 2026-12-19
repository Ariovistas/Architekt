"""CLI commands added in 1.0, run against the sample designs shipped in samples/."""
import json
import zipfile
from pathlib import Path

import pytest

from architekt.cli import main

ROOT = Path(__file__).resolve().parents[1]
DESIGNS = ROOT / "samples" / "designs"
USAGE = ROOT / "samples" / "usage"


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert "architekt 1.0.0" in capsys.readouterr().out


def test_no_command_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2 and "usage" in capsys.readouterr().err


def test_rules_lists_28(capsys):
    code, out, _ = run(capsys, "rules", "--json")
    rules = json.loads(out)
    assert code == 0 and len(rules) == 28
    code, out, _ = run(capsys, "rules")
    assert "NET-003" in out and "SEC-002" in out


def test_templates_list(capsys):
    code, out, _ = run(capsys, "templates")
    assert code == 0 and "aws-three-tier" in out and "gcp-multi-region" in out


@pytest.mark.parametrize("name", sorted(p.stem.removesuffix(".design") for p in DESIGNS.glob("*.design.json")))
def test_every_sample_design_validates_as_documented(capsys, name):
    code, out, _ = run(capsys, "validate", DESIGNS / f"{name}.design.json", "--json")
    report = json.loads(out)
    if name == "needs-review":
        assert code == 1 and report["summary"]["blockers"] == 2
        assert {"NET-003", "SEC-002", "SEC-008", "SEC-009"} <= {f["rule"] for f in report["findings"]}
    else:
        assert code == 0 and report["summary"]["blockers"] == 0


def test_validate_text_output_has_fix_hints(capsys):
    code, out, err = run(capsys, "validate", DESIGNS / "needs-review.design.json")
    assert code == 1
    text = out + err
    assert "NET-003" in text and "fix:" in text


def test_scenarios_command(capsys):
    code, out, _ = run(capsys, "scenarios", DESIGNS / "conceptual-redundant-service.design.json", "--json")
    assert code == 0
    assert isinstance(json.loads(out)["results"], list)


def test_sweep_and_fail_on_spof(capsys):
    f = DESIGNS / "conceptual-redundant-service.design.json"
    code, out, _ = run(capsys, "sweep", f, "--json")
    sweep = json.loads(out)
    names = {s["name"] for s in sweep["single_points_of_failure"]}
    assert code == 0 and {"edge-lb", "orders-db"} <= names
    code, _, _ = run(capsys, "sweep", f, "--fail-on-spof")
    assert code == 4


def test_diff_command(tmp_path, capsys):
    a = DESIGNS / "aws-private-network.design.json"
    doc = json.loads(a.read_text())
    next(n for n in doc["graph"]["nodes"] if n["name"] == "app-a")["name"] = "app-alpha"
    b = tmp_path / "b.json"
    b.write_text(json.dumps(doc))
    code, out, _ = run(capsys, "diff", a, b)
    assert code == 0 and "~ app-alpha: name app-a -> app-alpha" in out
    code, out, _ = run(capsys, "diff", a, a)
    assert "no semantic changes" in out
    code, out, _ = run(capsys, "diff", a, b, "--json")
    assert json.loads(out)["semantic_empty"] is False


def test_netplan_command(capsys):
    f = DESIGNS / "aws-private-network.design.json"
    code, out, _ = run(capsys, "netplan", f, "--network", "core-vpc", "--json")
    res = json.loads(out)
    assert code == 0 and res["next"] and res["next"] not in res["used"]
    code, _, err = run(capsys, "netplan", f, "--network", "no-such-vpc")
    assert code == 2 and "no single node" in err


def test_netplan_full_network_exits_5(tmp_path, capsys):
    doc = json.loads((DESIGNS / "aws-private-network.design.json").read_text())
    vpc = next(n for n in doc["graph"]["nodes"] if n["name"] == "core-vpc")
    vpc["properties"]["cidr"] = "10.20.0.0/23"
    for n in doc["graph"]["nodes"]:
        if n["name"] == "app-a":
            n["properties"]["cidr"] = "10.20.0.0/24"
        if n["name"] == "app-b":
            n["properties"]["cidr"] = "10.20.1.0/24"
    f = tmp_path / "full.json"
    f.write_text(json.dumps(doc))
    code, out, _ = run(capsys, "netplan", f, "--network", "core-vpc", "--prefix", "24")
    assert code == 5 and "none left" in out


def test_cost_with_peak_usage_is_incomplete(capsys):
    code, out, _ = run(capsys, "cost", DESIGNS / "conceptual-redundant-service.design.json",
                       "--assumptions", USAGE / "checkout-peak.json", "--json")
    res = json.loads(out)
    assert code == 3 and res["complete"] is False and res["known_subtotal"] == "666.40"


def test_cost_compare_command(capsys):
    f = DESIGNS / "conceptual-redundant-service.design.json"
    code, out, _ = run(capsys, "cost-compare", f, f, "--assumptions", USAGE / "checkout-month.json", "--json")
    res = json.loads(out)
    assert code == 0 and res["aligned_delta"] in ("0", "0.00")
    code, out, _ = run(capsys, "cost-compare", f, f, "--assumptions", USAGE / "checkout-month.json")
    assert "aligned delta" in out


def test_report_and_verify_bundle(tmp_path, capsys):
    out_dir = tmp_path / "rep"
    code, _, _ = run(capsys, "report", DESIGNS / "aws-three-tier.design.json", "--out", out_dir, "--title", "Three tier")
    assert code == 0
    for name in ("report.html", "report.md", "diagram.svg", "report-bundle.zip"):
        assert (out_dir / name).stat().st_size > 0
    code, out, _ = run(capsys, "verify-bundle", out_dir / "report-bundle.zip")
    assert code == 0 and json.loads(out)["ok"] is True


def test_verify_bundle_detects_tampering(tmp_path, capsys):
    out_dir = tmp_path / "rep"
    run(capsys, "report", DESIGNS / "aws-private-network.design.json", "--out", out_dir)
    src = out_dir / "report-bundle.zip"
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(bad, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename.endswith(".md"):
                data += b"\nsneaky edit\n"
            zout.writestr(info.filename, data)
    code, out, _ = run(capsys, "verify-bundle", bad)
    assert code == 1 and json.loads(out)["ok"] is False


def test_import_seed_doctor_backup_restore(tmp_path, capsys):
    data = tmp_path / "data"
    code, out, _ = run(capsys, "import", DESIGNS / "needs-review.design.json", "--data", data)
    assert code == 0 and "fresh IDs" in out
    code, out, _ = run(capsys, "seed", "--data", data)
    assert code == 0 and "created 8 sample project(s)" in out
    code, out, _ = run(capsys, "seed", "--data", data)
    assert "samples already present" in out
    code, out, _ = run(capsys, "doctor", "--data", data, "--json")
    doc = json.loads(out)
    assert code == 0 and doc["ok"] is True and doc["health"]["counts"]["projects"] == 9
    code, out, _ = run(capsys, "doctor", "--data", data)
    assert "integrity ok" in out
    backup = tmp_path / "backup"
    assert run(capsys, "backup", backup, "--data", data)[0] == 0
    assert run(capsys, "verify-backup", backup)[0] == 0
    target = tmp_path / "restored"
    code, out, _ = run(capsys, "restore", backup, target)
    assert code == 0 and "restored" in out
    code, out, _ = run(capsys, "doctor", "--data", target, "--json")
    assert json.loads(out)["health"]["counts"]["projects"] == 9


def test_restore_refuses_non_empty_target(tmp_path, capsys):
    data = tmp_path / "data"
    run(capsys, "seed", "--data", data)
    backup = tmp_path / "backup"
    run(capsys, "backup", backup, "--data", data)
    target = tmp_path / "busy"
    target.mkdir()
    (target / "something.txt").write_text("x")
    code, _, err = run(capsys, "restore", backup, target)
    assert code != 0 and "error" in err


def test_restore_refuses_tampered_backup(tmp_path, capsys):
    data = tmp_path / "data"
    run(capsys, "seed", "--data", data)
    backup = tmp_path / "backup"
    run(capsys, "backup", backup, "--data", data)
    db = backup / "architekt.sqlite3"
    db.write_bytes(db.read_bytes() + b"tampered")
    code, out, _ = run(capsys, "verify-backup", backup)
    assert code != 0
    code, _, err = run(capsys, "restore", backup, tmp_path / "t2")
    assert code != 0 and "verification" in err
    assert not (tmp_path / "t2" / "architekt.sqlite3").exists()
