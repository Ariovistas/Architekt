"""Property-based tests (Hypothesis) for the pure engines: CIDR math, canonical JSON and hashing."""
import ipaddress
import json
import random

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from architekt import netmath
from architekt.canonical import canonical_dumps, digest, loads_strict
from architekt.graph import parse_graph
from conftest import graph, node

SETTINGS = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


@st.composite
def prefixes(draw, min_len=8, max_len=30):
    length = draw(st.integers(min_len, max_len))
    start = draw(st.integers(0, 2**32 - 1)) & ~((1 << (32 - length)) - 1)
    return netmath.prefix_from_ints(start, length)


@st.composite
def outer_and_used(draw):
    outer = draw(prefixes(8, 24))
    used = []
    for _ in range(draw(st.integers(0, 8))):
        length = draw(st.integers(outer.length, min(outer.length + 8, 30)))
        size = 1 << (32 - length)
        offset = draw(st.integers(0, (outer.size // size) - 1)) * size
        used.append(netmath.prefix_from_ints(outer.start + offset, length))
    return outer, used


@SETTINGS
@given(prefixes())
def test_parse_round_trips_canonical_prefixes(p):
    parsed = netmath.parse_prefix(p.text)
    assert parsed.prefix == p
    assert ipaddress.IPv4Network(p.text).num_addresses == p.size


@SETTINGS
@given(st.integers(0, 2**32 - 1), st.integers(1, 30))
def test_host_bits_get_a_suggestion(addr, length):
    text = f"{ipaddress.IPv4Address(addr)}/{length}"
    parsed = netmath.parse_prefix(text)
    net = ipaddress.IPv4Network(text, strict=False)
    if f"{net.network_address}/{length}" == text:
        assert parsed.prefix is not None
    else:
        assert parsed.prefix is None and parsed.suggestion == f"{net.network_address}/{length}"


@SETTINGS
@given(st.text(max_size=24))
def test_parse_never_raises(text):
    netmath.parse_prefix(text)


@SETTINGS
@given(outer_and_used())
def test_free_blocks_are_disjoint_aligned_and_inside(case):
    outer, used = case
    free = netmath.free_blocks(outer, used, limit=10_000)
    for b in free:
        assert netmath.contains(outer, b)
        assert b.start % b.size == 0
        assert not any(u.start <= b.end and b.start <= u.end for u in used)
    for a, b in zip(free, free[1:], strict=False):
        assert a.end < b.start
    # Free space plus used space (merged, clipped to the outer block) covers the block exactly.
    covered = sum(b.size for b in free)
    merged, cursor = 0, outer.start
    for s, e in sorted((max(u.start, outer.start), min(u.end, outer.end)) for u in used):
        s = max(s, cursor)
        if s <= e:
            merged += e - s + 1
            cursor = e + 1
    assert covered + merged == outer.size


@SETTINGS
@given(outer_and_used(), st.integers(16, 30))
def test_next_free_is_free_and_first(case, length):
    outer, used = case
    nxt = netmath.next_free(outer, used, length)
    if length < outer.length:
        assert nxt is None
        return
    if nxt is None:
        return
    assert nxt.length == length and netmath.contains(outer, nxt)
    assert not any(u.start <= nxt.end and nxt.start <= u.end for u in used)
    size = 1 << (32 - length)
    for start in range(outer.start, nxt.start, size):
        if start - outer.start > 64 * size:
            break
        cand = netmath.prefix_from_ints(start, length)
        assert any(u.start <= cand.end and cand.start <= u.end for u in used)


@SETTINGS
@given(st.lists(prefixes(16, 28), min_size=0, max_size=12))
def test_find_overlaps_matches_brute_force(ps):
    items = [(f"n{i}", p) for i, p in enumerate(ps)]
    found, truncated = netmath.find_overlaps(items)
    assert not truncated
    expect = {frozenset((a[0], b[0])) for i, a in enumerate(items) for b in items[i + 1:]
              if a[1].start <= b[1].end and b[1].start <= a[1].end}
    got = {frozenset((o.a, o.b)) for o in found}
    assert got == expect


json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53), 2**53) | st.text(max_size=12),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=20,
)


@SETTINGS
@given(json_values)
def test_canonical_is_stable_and_round_trips(value):
    text = canonical_dumps(value)
    assert loads_strict(text) == value
    assert canonical_dumps(json.loads(text)) == text
    assert digest(value) == digest(json.loads(text))


@SETTINGS
@given(st.dictionaries(st.text(min_size=1, max_size=6), st.integers(), min_size=2, max_size=6), st.randoms())
def test_digest_ignores_key_order(d, rnd):
    keys = list(d)
    rnd.shuffle(keys)
    assert digest(d) == digest({k: d[k] for k in keys})


@SETTINGS
@given(st.integers(0, 10_000))
def test_semantic_hash_ignores_list_order(seed):
    from architekt.catalog import load_catalog

    cat = load_catalog()
    vpc = node("aws.vpc", "v", region="us-east-1", cidr="10.0.0.0/16")
    subs = [node("aws.subnet", f"s{i}", zone="us-east-1a", cidr=f"10.0.{i}.0/24") for i in range(4)]
    from conftest import edge

    edges = [edge("contains", vpc, s) for s in subs]
    doc = graph([vpc, *subs], edges)
    rnd = random.Random(seed)
    shuffled = json.loads(json.dumps(doc))
    rnd.shuffle(shuffled["nodes"])
    rnd.shuffle(shuffled["edges"])
    assert parse_graph(doc, cat).semantic_hash() == parse_graph(shuffled, cat).semantic_hash()
