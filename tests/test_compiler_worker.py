import json
import stat
import sys

import pytest

from architekt import compiler, worker
from architekt.errors import ExportBlocked
from architekt.validation import validate
from conftest import by_name, template_graph


def build(parse, catalog, doc):
    g = parse(doc)
    return compiler.compile_module(g, catalog, validate(g, catalog))


@pytest.mark.parametrize("tpl", ["aws-private-network", "azure-private-network", "gcp-private-network"])
def test_byte_identical_and_structurally_valid(parse, catalog, tpl):
    doc = template_graph(tpl)
    a = compiler.bundle_zip(build(parse, catalog, doc)["files"])
    doc["nodes"].reverse()
    b = compiler.bundle_zip(build(parse, catalog, doc)["files"])
    assert a == b
    v = worker.validate_bundle(a)
    assert v["structure"]["status"] == "STRUCTURE_VALID", v
    assert v["schema"]["status"] == "NOT_RUN"


def test_names_are_escaped_not_interpolated(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "core-vpc")["name"] = "x${file(\"/etc/passwd\")}%{if true}"
    files = build(parse, catalog, doc)["files"]
    text = files["main.tf.json"].decode()
    assert "$${file" in text and "%%{if" in text
    assert worker.check_structure(files)["status"] == "STRUCTURE_VALID"


def test_concept_design_blocks_export(parse, catalog):
    g = parse(template_graph("conceptual-redundant-service"))
    with pytest.raises(ExportBlocked):
        compiler.compile_module(g, catalog, validate(g, catalog))


def test_stale_validation_rejected(parse, catalog):
    doc = template_graph("aws-private-network")
    report = validate(parse(doc), catalog)
    by_name(doc, "app-a")["properties"]["cidr"] = "10.20.7.0/24"
    with pytest.raises(ExportBlocked):
        compiler.compile_module(parse(doc), catalog, report)


def test_worker_rejects_tampered_bundles(parse, catalog):
    files = dict(build(parse, catalog, template_graph("aws-private-network"))["files"])
    main = json.loads(files["main.tf.json"])
    main["resource"]["null_resource"] = {"x": {"provisioner": {"local-exec": {"command": "id"}}}}
    files["main.tf.json"] = json.dumps(main).encode()
    r = worker.check_structure(files)
    assert r["status"] == "STRUCTURE_INVALID"
    files2 = dict(build(parse, catalog, template_graph("aws-private-network"))["files"])
    files2["extra.tf"] = b"resource {}"
    assert worker.check_structure(files2)["status"] == "STRUCTURE_INVALID"


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell script as a fake tofu")
def test_fake_tofu_runs_offline(parse, catalog, tmp_path, monkeypatch):
    fake = tmp_path / "tofu"
    fake.write_text("#!/bin/sh\n"
                    "case \"$1\" in init) exit 0;; validate) echo '{\"valid\": true, \"error_count\": 0, \"diagnostics\": []}';; esac\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setenv("ARCHITEKT_TOFU", str(fake))
    monkeypatch.setenv("ARCHITEKT_PROVIDER_MIRROR", str(mirror))
    data = compiler.bundle_zip(build(parse, catalog, template_graph("aws-private-network"))["files"])
    v = worker.validate_bundle(data)
    assert v["schema"]["status"] in ("SCHEMA_VALID", "VALID"), v
