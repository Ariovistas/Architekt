import pytest

from architekt import validation
from architekt.validation import Rule, validate
from conftest import by_name, graph, node, template_graph


def findings(report, rule):
    return [f for f in report["findings"] if f["rule"] == rule]


@pytest.mark.parametrize("tpl", ["aws-private-network", "azure-private-network", "gcp-private-network"])
def test_templates_are_clean_and_exportable(parse, catalog, tpl):
    r = validate(parse(template_graph(tpl)), catalog)
    assert r["findings"] == []
    assert r["export"]["eligible"]


def test_overlap_has_witness_and_blocks_export(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-b")["properties"]["cidr"] = "10.20.1.128/25"
    r = validate(parse(doc), catalog)
    [f] = findings(r, "NET-003")
    assert f["status"] == "FAIL" and "10.20.1.128 - 10.20.1.255" in f["message"]
    assert not r["export"]["eligible"]


def test_subnet_outside_network(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-a")["properties"]["cidr"] = "10.99.1.0/24"
    assert findings(validate(parse(doc), catalog), "NET-002")[0]["status"] == "FAIL"


def test_zone_in_wrong_region(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-a")["properties"]["zone"] = "eu-west-1a"
    fs = findings(validate(parse(doc), catalog), "PLACE-001")
    assert fs and fs[0]["status"] == "FAIL"


def test_min_zones_spread(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-b")["properties"]["zone"] = "us-east-1a"
    assert findings(validate(parse(doc), catalog), "PLACE-002")


def test_host_bits_finding_suggests_fix(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-a")["properties"]["cidr"] = "10.20.1.7/24"
    [f] = findings(validate(parse(doc), catalog), "NET-001")
    assert "10.20.1.0/24" in (f["remediation"] or "") + f["message"]


def test_public_ssh_flagged(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-sg")["properties"]["ingress"] = [{"source": "0.0.0.0/0", "protocol": "tcp", "port": 22}]
    r = validate(parse(doc), catalog)
    assert findings(r, "SEC-002")


def test_secret_like_property_is_redacted(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "core-vpc")["properties"]["db_password"] = "hunter2"
    r = validate(parse(doc), catalog)
    assert findings(r, "SEC-005")
    assert "hunter2" not in str(r)


def test_unknown_kind_is_unknown_not_pass(parse, catalog):
    r = validate(parse(graph([node("aws.quantum_router", "q")])), catalog)
    assert findings(r, "CAT-001")[0]["status"] in ("UNKNOWN", "FAIL")
    assert not r["export"]["eligible"]


def test_crashing_rule_reports_error(parse, catalog):
    def boom(ctx):
        raise RuntimeError("bug")
    rules = validation.RULES + (Rule("TEST-999", "explodes", boom),)
    r = validate(parse(template_graph("aws-private-network")), catalog, rules)
    row = next(x for x in r["rules"] if x["rule"] == "TEST-999")
    assert row["status"] == "ERROR"
    assert r["summary"]["blockers"] >= 1 and not r["export"]["eligible"]


def test_dependency_cycle(parse, catalog):
    a, b = node("generic.service", "a"), node("generic.service", "b")
    doc = graph([a, b], requirements=[
        {"id": "00000000-0000-4000-8000-000000000001", "node": a["id"], "members": [b["id"]], "k": 1},
        {"id": "00000000-0000-4000-8000-000000000002", "node": b["id"], "members": [a["id"]], "k": 1}])
    assert findings(validate(parse(doc), catalog), "DEP-001")[0]["status"] == "FAIL"


def test_validation_is_deterministic(parse, catalog):
    doc = template_graph("conceptual-redundant-service")
    a, b = validate(parse(doc), catalog), validate(parse(doc), catalog)
    a.pop("duration_ms")
    b.pop("duration_ms")
    assert a == b


def test_mixed_providers_not_exportable(parse, catalog):
    doc = template_graph("aws-private-network")
    doc["nodes"].append(node("gcp.network", "other-net"))
    r = validate(parse(doc), catalog)
    assert not r["export"]["eligible"]
