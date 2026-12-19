"""The 1.0 rules (NET-005/006, ROUTE-001/002, SEC-006..009, RES-001/002) and accepted risks (SUP-001)."""
import pytest

from architekt.validation import RULES, rules_metadata, validate
from conftest import by_name, edge, graph, nid, node, template_graph

AS_OF = "2026-12-18"


def run(parse, catalog, doc, as_of=AS_OF):
    return validate(parse(doc), catalog, as_of=as_of)


def hits(result, rule):
    return [f for f in result["findings"] if f["rule"] == rule]


def row(result, rule):
    return next(r for r in result["rules"] if r["rule"] == rule)


# ---- address space ------------------------------------------------------------------
@pytest.mark.parametrize("cidr,ok", [("10.20.0.0/16", True), ("10.0.0.0/12", False), ("10.20.0.0/29", False)])
def test_net005_vpc_size_limits(parse, catalog, cidr, ok):
    doc = template_graph("aws-private-network")
    by_name(doc, "core-vpc")["properties"]["cidr"] = cidr
    for s in ("app-a", "app-b"):
        by_name(doc, s)["properties"]["cidr"] = cidr  # keep subnets inside, overlap is another rule
    found = [f for f in hits(run(parse, catalog, doc), "NET-005") if by_name(doc, "core-vpc")["id"] in f["nodes"]]
    assert (not found) == ok
    if found:
        assert found[0]["blocks_export"] and found[0]["evidence"]["allowed"] == "/16 to /28"


def test_net005_reports_usable_addresses(parse, catalog):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-a")["properties"]["cidr"] = "10.20.1.0/30"
    [f] = hits(run(parse, catalog, doc), "NET-005")
    assert f["evidence"]["addresses"] == 4 and f["evidence"]["usable"] == 0


@pytest.mark.parametrize("cidr,private", [("10.20.0.0/16", True), ("172.16.0.0/16", True), ("192.168.0.0/16", True),
                                          ("100.64.0.0/16", True), ("203.0.113.0/24", False), ("8.8.0.0/16", False)])
def test_net006_private_ranges(parse, catalog, cidr, private):
    doc = template_graph("azure-private-network")
    vnet = by_name(doc, "vnet-core")
    vnet["properties"]["cidr"] = cidr
    found = [f for f in hits(run(parse, catalog, doc), "NET-006") if vnet["id"] in f["nodes"]]
    assert (not found) == private
    if found:
        assert found[0]["severity"] == "warning" and not found[0]["blocks_export"]


# ---- routes -------------------------------------------------------------------------
def test_route002_subnet_without_route_table(parse, catalog):
    doc = template_graph("aws-three-tier")
    rt = by_name(doc, "private-rt")
    doc["edges"] = [e for e in doc["edges"] if not (e["kind"] == "associates" and e["source"] == rt["id"])]
    res = run(parse, catalog, doc)
    names = sorted(f["message"].split(":")[0] for f in hits(res, "ROUTE-002"))
    assert names == ["app-a", "app-b", "data-a", "data-b"]
    assert all(f["status"] == "UNKNOWN" for f in hits(res, "ROUTE-002"))


def test_route001_two_route_tables_on_one_subnet(parse, catalog):
    doc = template_graph("aws-three-tier")
    doc["edges"].append(edge("associates", by_name(doc, "public-rt"), by_name(doc, "app-a")))
    [f] = hits(run(parse, catalog, doc), "ROUTE-001")
    assert "2 route tables" in f["message"] and f["blocks_export"]


def test_route001_route_table_from_another_network(parse, catalog):
    doc = template_graph("aws-private-network")
    other = node("aws.vpc", "other-vpc", region="us-east-1", cidr="10.30.0.0/16", min_zones=1)
    other_rt = node("aws.route_table", "other-rt")
    doc["nodes"] += [other, other_rt]
    doc["edges"] += [edge("contains", other, other_rt), edge("associates", other_rt, by_name(doc, "app-a"))]
    msgs = [f["message"] for f in hits(run(parse, catalog, doc), "ROUTE-001")]
    assert any("belongs to other-vpc" in m for m in msgs)


def test_route_rules_not_applicable_on_gcp(parse, catalog):
    res = run(parse, catalog, template_graph("gcp-private-network"))
    assert row(res, "ROUTE-002")["status"] == "NOT_APPLICABLE"


# ---- security boundaries --------------------------------------------------------------
def vm_in(doc, subnet_name, name="vm-1"):
    vm = node("aws.vm", name, zone=by_name(doc, subnet_name)["properties"]["zone"])
    doc["nodes"].append(vm)
    doc["edges"].append(edge("contains", by_name(doc, subnet_name), vm))
    return vm


def test_sec006_policy_attached_across_networks(parse, catalog):
    doc = template_graph("aws-private-network")
    vm = vm_in(doc, "app-a")
    other = node("aws.vpc", "other-vpc", region="us-east-1", cidr="10.30.0.0/16", min_zones=1)
    sg = node("aws.security_group", "other-sg", ingress=[])
    doc["nodes"] += [other, sg]
    doc["edges"] += [edge("contains", other, sg), edge("attaches", sg, vm)]
    [f] = hits(run(parse, catalog, doc), "SEC-006")
    assert f["status"] == "FAIL" and f["blocks_export"] and "other-sg belongs to other-vpc" in f["message"]


def test_sec006_same_network_passes(parse, catalog):
    doc = template_graph("aws-private-network")
    vm = vm_in(doc, "app-a")
    doc["edges"].append(edge("attaches", by_name(doc, "app-sg"), vm))
    res = run(parse, catalog, doc)
    assert not hits(res, "SEC-006") and row(res, "SEC-006")["status"] == "PASS"


def internet_doc(target_kind="generic.service", **traffic):
    net = node("generic.internet", "internet")
    tgt = node(target_kind, "front", zone="us-east-1a")
    e = edge("traffic", net, tgt)
    e["properties"] = traffic
    return graph([net, tgt], [e])


def test_sec007_internet_straight_to_service(parse, catalog):
    [f] = hits(run(parse, catalog, internet_doc()), "SEC-007")
    assert f["status"] == "FAIL" and not f["blocks_export"]


def test_sec007_reviewed_edge_passes(parse, catalog):
    assert not hits(run(parse, catalog, internet_doc(reviewed=True)), "SEC-007")


def test_sec007_load_balancer_needs_protocol_and_port(parse, catalog):
    [f] = hits(run(parse, catalog, internet_doc("generic.load_balancer")), "SEC-007")
    assert f["status"] == "UNKNOWN"
    assert not hits(run(parse, catalog, internet_doc("generic.load_balancer", protocol="tcp", port=443)), "SEC-007")


def sg_rules(*rules):
    doc = template_graph("aws-private-network")
    by_name(doc, "app-sg")["properties"]["ingress"] = list(rules)
    return doc


@pytest.mark.parametrize("rule,wide", [
    ({"source": "10.20.0.0/16", "protocol": "tcp", "port": 443, "description": "x"}, False),
    ({"source": "10.20.0.0/16", "protocol": "tcp", "port": "8000-9023", "description": "x"}, False),
    ({"source": "10.20.0.0/16", "protocol": "tcp", "port": "8000-9024", "description": "x"}, True),
    ({"source": "10.20.0.0/16", "protocol": "udp", "port": "1-65535", "description": "x"}, True),
    ({"source": "10.20.0.0/16", "protocol": "all", "description": "x"}, True),
    ({"source": "10.20.0.0/16", "protocol": "icmp", "description": "x"}, False),
])
def test_sec008_wide_port_ranges(parse, catalog, rule, wide):
    assert bool(hits(run(parse, catalog, sg_rules(rule)), "SEC-008")) == wide


def test_sec008_skips_internet_sources_left_to_sec002(parse, catalog):
    doc = sg_rules({"source": "0.0.0.0/0", "protocol": "tcp", "port": "1-65535", "description": "x"})
    res = run(parse, catalog, doc)
    assert not hits(res, "SEC-008") and hits(res, "SEC-002")


@pytest.mark.parametrize("desc,flagged", [("HTTPS from the app tier", False), ("", True), ("   ", True), (None, True)])
def test_sec009_rule_descriptions(parse, catalog, desc, flagged):
    rule = {"source": "10.20.0.0/16", "protocol": "tcp", "port": 443}
    if desc is not None:
        rule["description"] = desc
    found = hits(run(parse, catalog, sg_rules(rule)), "SEC-009")
    assert bool(found) == flagged
    if found:
        assert found[0]["severity"] == "info" and found[0]["evidence"]["rule_index"] == 0


# ---- resilience ---------------------------------------------------------------------
def svc(name, zone=None):
    return node("generic.service", name, **({"zone": zone} if zone else {}))


def req(owner, members, k):
    return {"id": nid(), "node": owner["id"], "members": [m["id"] for m in members], "k": k}


def test_res001_group_in_one_zone(parse, catalog):
    a, b, owner = svc("a", "us-east-1a"), svc("b", "us-east-1a"), svc("owner", "us-east-1c")
    [f] = hits(run(parse, catalog, graph([a, b, owner], requirements=[req(owner, [a, b], 1)])), "RES-001")
    assert f["status"] == "FAIL" and f["evidence"] == {"requirement": f["evidence"]["requirement"], "zone": "us-east-1a", "remaining": 0}


def test_res001_spread_group_passes(parse, catalog):
    a, b, owner = svc("a", "us-east-1a"), svc("b", "us-east-1b"), svc("owner", "us-east-1c")
    res = run(parse, catalog, graph([a, b, owner], requirements=[req(owner, [a, b], 1)]))
    assert not hits(res, "RES-001") and row(res, "RES-001")["status"] == "PASS"


def test_res001_two_of_three_needs_three_zones(parse, catalog):
    a, b, c, owner = svc("a", "us-east-1a"), svc("b", "us-east-1a"), svc("c", "us-east-1b"), svc("owner")
    [f] = hits(run(parse, catalog, graph([a, b, c, owner], requirements=[req(owner, [a, b, c], 2)])), "RES-001")
    assert f["evidence"]["remaining"] == 1


def test_res001_unplaced_member_is_unknown(parse, catalog):
    a, b, owner = svc("a", "us-east-1a"), svc("b"), svc("owner")
    [f] = hits(run(parse, catalog, graph([a, b, owner], requirements=[req(owner, [a, b], 1)])), "RES-001")
    assert f["status"] == "UNKNOWN" and "b have no zone" in f["message"]


def test_res001_ignores_groups_without_redundancy(parse, catalog):
    a, owner = svc("a", "us-east-1a"), svc("owner")
    assert row(run(parse, catalog, graph([a, owner], requirements=[req(owner, [a], 1)])), "RES-001")["status"] == "NOT_APPLICABLE"


def test_res002_shared_dependency_in_redundant_concept(parse, catalog):
    res = run(parse, catalog, template_graph("conceptual-redundant-service"))
    [f] = hits(res, "RES-002")
    assert "orders-db" in f["message"] and f["severity"] == "warning"


def test_resilient_concept_is_clean(parse, catalog):
    res = run(parse, catalog, template_graph("conceptual-resilient-service"))
    assert res["findings"] == [] and res["summary"]["blockers"] == 0


# ---- accepted risks -----------------------------------------------------------------
def suppression(rule, node_id=None, expires="2099-01-01", reason="Accepted for the pilot by the platform team"):
    return {"id": nid(), "rule": rule, "node": node_id, "reason": reason, "expires": expires}


def test_suppression_marks_warning_as_accepted(parse, catalog):
    doc = template_graph("conceptual-redundant-service")
    doc["suppressions"] = [suppression("RES-002", by_name(doc, "checkout")["id"])]
    res = run(parse, catalog, doc)
    [f] = hits(res, "RES-002")
    assert f["suppressed"]["reason"].startswith("Accepted") and res["summary"]["suppressed"] == 1
    assert row(res, "RES-002")["status"] == "ACCEPTED" and not hits(res, "SUP-001")


def test_expired_suppression_shows_finding_again(parse, catalog):
    doc = template_graph("conceptual-redundant-service")
    doc["suppressions"] = [suppression("RES-002", expires="2026-01-01")]
    res = run(parse, catalog, doc)
    assert "suppressed" not in hits(res, "RES-002")[0] or not hits(res, "RES-002")[0].get("suppressed")
    [meta] = hits(res, "SUP-001")
    assert "expired on 2026-01-01" in meta["message"]


def test_suppression_expiry_is_relative_to_as_of(parse, catalog):
    doc = template_graph("conceptual-redundant-service")
    doc["suppressions"] = [suppression("RES-002", expires="2027-06-30")]
    assert hits(run(parse, catalog, doc, as_of="2027-06-30"), "RES-002")[0].get("suppressed")
    assert not hits(run(parse, catalog, doc, as_of="2027-07-01"), "RES-002")[0].get("suppressed")


def test_stale_suppression_reported(parse, catalog):
    doc = template_graph("conceptual-resilient-service")
    doc["suppressions"] = [suppression("RES-002")]
    [meta] = hits(run(parse, catalog, doc), "SUP-001")
    assert "matches no current finding" in meta["message"] and meta["severity"] == "info"


def test_suppression_cannot_hide_a_blocker(parse, catalog):
    doc = sg_rules({"source": "0.0.0.0/0", "protocol": "tcp", "port": 22, "description": "x"})
    doc["suppressions"] = [suppression("SEC-002")]
    res = run(parse, catalog, doc)
    assert not hits(res, "SEC-002")[0].get("suppressed")
    assert any("cannot hide a blocker" in f["message"] for f in hits(res, "SUP-001"))
    assert not res["export"]["eligible"]


def test_suppression_scoped_to_other_node_does_not_apply(parse, catalog):
    doc = template_graph("conceptual-redundant-service")
    doc["suppressions"] = [suppression("RES-002", by_name(doc, "edge-lb")["id"])]
    res = run(parse, catalog, doc)
    assert not hits(res, "RES-002")[0].get("suppressed") and hits(res, "SUP-001")


@pytest.mark.parametrize("bad", [{"id": "not-a-uuid"}, {"rule": "nope"}, {"expires": "next year"}, {"reason": ""}, {"node": "missing"}])
def test_bad_suppressions_rejected(parse, bad):
    from architekt.errors import InvalidInput
    doc = template_graph("conceptual-redundant-service")
    doc["suppressions"] = [{**suppression("RES-002"), **bad}]
    with pytest.raises(InvalidInput):
        parse(doc)


# ---- metadata -----------------------------------------------------------------------
def test_rules_metadata_covers_every_rule():
    meta = rules_metadata()
    assert [m["id"] for m in meta] == [r.id for r in RULES]
    assert len(meta) == 28
    for m in meta:
        assert m["severity"] in ("blocker", "warning", "info") and m["why"] and m["title"]
        assert m["blocks_export"] == (m["severity"] == "blocker")
