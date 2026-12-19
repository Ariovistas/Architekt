import json

from architekt.cli import main


def test_demo_runs_end_to_end(tmp_path, capsys):
    assert main(["demo", "--data", str(tmp_path / "d"), "--out", str(tmp_path / "out")]) == 0
    out = capsys.readouterr().out
    assert "NET-003" in out and "rebuilt byte-identical: True" in out and "INCOMPLETE" in out
    main_tf = json.loads((tmp_path / "out" / "main.tf.json").read_text())
    assert "aws_vpc" in main_tf["resource"]
    assert (tmp_path / "out" / "report.html").exists()


def test_validate_export_and_cost_commands(tmp_path, capsys):
    assert main(["templates", "--write", "aws-private-network"]) == 0
    g = tmp_path / "g.json"
    g.write_text(capsys.readouterr().out)
    assert main(["validate", str(g)]) == 0
    assert main(["export", str(g), "--out", str(tmp_path / "mod")]) == 0
    assert (tmp_path / "mod" / "main.tf.json").exists()
    bad = json.loads(g.read_text())
    next(n for n in bad["nodes"] if n["name"] == "app-b")["properties"]["cidr"] = "10.20.1.0/24"
    g.write_text(json.dumps(bad))
    assert main(["validate", str(g)]) == 1
    assert main(["export", str(g), "--out", str(tmp_path / "mod2")]) == 1


def test_bad_json_gives_clean_error(tmp_path, capsys):
    f = tmp_path / "x.json"
    f.write_text('{"nodes": [], "nodes": []}')
    assert main(["validate", str(f)]) == 2
    assert "error" in capsys.readouterr().err
