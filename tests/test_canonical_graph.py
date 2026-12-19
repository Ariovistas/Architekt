import pytest

from architekt.canonical import canonical_dumps, loads_strict
from architekt.errors import InvalidInput
from architekt.graph import parse_layout
from conftest import by_name, edge, graph, nid, node, template_graph


def test_duplicate_keys_rejected():
    with pytest.raises(InvalidInput):
        loads_strict('{"a": 1, "a": 2}')


@pytest.mark.parametrize("text", ['{"a": NaN}', '{"a": Infinity}', "[" * 40 + "]" * 40])
def test_bad_json_rejected(text):
    with pytest.raises(InvalidInput):
        loads_strict(text)


def test_canonical_is_key_order_independent():
    assert canonical_dumps({"b": 1, "a": [2, {"d": 3, "c": 4}]}) == canonical_dumps({"a": [2, {"c": 4, "d": 3}], "b": 1})


def test_semantic_hash_ignores_order_and_layout(parse):
    doc = template_graph("aws-private-network")
    g1 = parse(doc)
    doc["nodes"].reverse()
    doc["edges"].reverse()
    g2 = parse(doc)
    assert g1.semantic_hash() == g2.semantic_hash()
    by_name(doc, "app-a")["properties"]["cidr"] = "10.20.9.0/24"
    assert parse(doc).semantic_hash() != g1.semantic_hash()


def _vpc():
    return node("aws.vpc", "vpc", region="us-east-1", cidr="10.0.0.0/16")


@pytest.mark.parametrize("mutate,word", [
    (lambda d: d["nodes"].append(dict(d["nodes"][0])), "duplicate"),
    (lambda d: d["edges"].append({"id": nid(), "kind": "contains", "source": d["nodes"][0]["id"], "target": nid(), "properties": {}}), "does not reference"),
    (lambda d: d["edges"].append({"id": nid(), "kind": "contains", "source": d["nodes"][0]["id"], "target": d["nodes"][0]["id"], "properties": {}}), "self"),
    (lambda d: d["nodes"][0].update(surprise=1), "unknown"),
    (lambda d: d["nodes"][0].update(id="not-a-uuid"), "uuid"),
    (lambda d: d["nodes"][0]["properties"].update(weight=1.5), "decimal"),
])
def test_graph_rejections(parse, mutate, word):
    doc = graph([_vpc()])
    mutate(doc)
    with pytest.raises(InvalidInput) as exc:
        parse(doc)
    assert word in exc.value.message.lower()


def test_invalid_edge_endpoint_rejected(parse):
    sub = node("aws.subnet", "s", zone="us-east-1a", cidr="10.0.1.0/24")
    vpc = _vpc()
    with pytest.raises(InvalidInput):
        parse(graph([vpc, sub], [edge("contains", sub, vpc)]))   # subnet cannot contain a VPC


def test_two_parents_rejected(parse):
    v1, v2 = _vpc(), _vpc()
    v2["name"] = "vpc2"
    sub = node("aws.subnet", "s", zone="us-east-1a", cidr="10.0.1.0/24")
    with pytest.raises(InvalidInput):
        parse(graph([v1, v2, sub], [edge("contains", v1, sub), edge("contains", v2, sub)]))


def test_unknown_kind_is_kept_for_validation(parse):
    g = parse(graph([node("aws.quantum_router", "q")]))
    assert len(g.nodes) == 1


def test_layout_drops_stale_nodes_and_rejects_bad_numbers(parse):
    v = _vpc()
    g = parse(graph([v]))
    assert parse_layout({"positions": {nid(): {"x": 1, "y": 2}}}, g) == {"positions": {}}
    with pytest.raises(InvalidInput):
        parse_layout({"positions": {v["id"]: {"x": 1e9, "y": 2}}}, g)
