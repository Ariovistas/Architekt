import ipaddress
import itertools
import random

from architekt.netmath import contains, find_overlaps, parse_prefix


def test_host_bits_suggestion():
    r = parse_prefix("10.0.1.5/24")
    assert r.prefix is None and r.suggestion == "10.0.1.0/24"


def test_rejects_ipv6_and_garbage():
    assert parse_prefix("2001:db8::/32").prefix is None
    assert parse_prefix("10.0.0.0/33").prefix is None
    assert parse_prefix(42).prefix is None


def test_contains():
    assert contains(parse_prefix("10.0.0.0/16").prefix, parse_prefix("10.0.5.0/24").prefix)
    assert not contains(parse_prefix("10.0.0.0/16").prefix, parse_prefix("10.1.0.0/24").prefix)


def test_sweep_matches_brute_force_oracle():
    rng = random.Random(7)
    for _ in range(200):
        items = []
        for i in range(rng.randint(2, 12)):
            length = rng.randint(18, 28)
            net = ipaddress.ip_network(((10 << 24) + rng.randint(0, 2**16 - 1), length), strict=False)
            items.append((f"n{i:02d}", parse_prefix(str(net)).prefix))
        got, truncated = find_overlaps(items)
        assert not truncated
        expected = set()
        for (a, pa), (b, pb) in itertools.combinations(items, 2):
            if pa.start <= pb.end and pb.start <= pa.end:
                expected.add(tuple(sorted((a, b))))
        assert {(o.a, o.b) for o in got} == expected
        for o in got:   # witness lies inside both prefixes
            pa = dict(items)[o.a]
            pb = dict(items)[o.b]
            assert max(pa.start, pb.start) == o.start and min(pa.end, pb.end) == o.end


def test_cap_truncates():
    p = parse_prefix("10.0.0.0/24").prefix
    got, truncated = find_overlaps([(f"n{i}", p) for i in range(10)], cap=5)
    assert truncated and len(got) == 5
