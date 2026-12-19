"""IPv4 prefix arithmetic.

Prefixes become closed integer intervals ``[start, end]`` with ``end = start + 2**(32-p) - 1``.
Overlaps are found with a sort-and-sweep, which is O(n log n + k) for k reported pairs, and each
overlap carries a witness interval ``max(startA, startB) .. min(endA, endB)``.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass


@dataclass(frozen=True)
class Prefix:
    text: str
    start: int
    end: int
    length: int

    @property
    def size(self) -> int:
        return self.end - self.start + 1


@dataclass(frozen=True)
class ParseResult:
    prefix: Prefix | None
    error: str | None = None
    suggestion: str | None = None


def int_to_ip(value: int) -> str:
    return str(ipaddress.IPv4Address(value))


def parse_prefix(text: object) -> ParseResult:
    """Parse an IPv4 CIDR. Host bits set (e.g. 10.0.1.5/24) is an error with a suggested fix."""
    if not isinstance(text, str) or "/" not in text:
        return ParseResult(None, "not an IPv4 CIDR such as 10.0.0.0/16")
    raw = text.strip()
    if raw != text:
        return ParseResult(None, "CIDR has surrounding spaces", raw)
    addr_part, _, len_part = raw.partition("/")
    if not len_part.isdigit() or len(len_part) > 2:
        return ParseResult(None, "prefix length must be a number from 0 to 32")
    try:
        net = ipaddress.IPv4Network(raw, strict=False)
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError):
        return ParseResult(None, "not a valid IPv4 CIDR (IPv6 is not modelled yet)")
    canonical = f"{net.network_address}/{net.prefixlen}"
    if str(ipaddress.IPv4Address(addr_part)) != addr_part:
        return ParseResult(None, "address is not in canonical dotted form", canonical)
    if canonical != raw:
        return ParseResult(None, "host bits are set; this is not a network address", canonical)
    start = int(net.network_address)
    return ParseResult(Prefix(raw, start, start + net.num_addresses - 1, net.prefixlen))


def contains(outer: Prefix, inner: Prefix) -> bool:
    return outer.start <= inner.start and inner.end <= outer.end


@dataclass(frozen=True)
class Overlap:
    a: str
    b: str
    start: int
    end: int

    @property
    def witness(self) -> str:
        if self.start == self.end:
            return int_to_ip(self.start)
        return f"{int_to_ip(self.start)} - {int_to_ip(self.end)}"


def find_overlaps(items: list[tuple[str, Prefix]], cap: int = 10_000) -> tuple[list[Overlap], bool]:
    """Report every overlapping pair (ids ordered) up to ``cap``. Returns (overlaps, truncated)."""
    ordered = sorted(items, key=lambda t: (t[1].start, t[1].end, t[0]))
    active: list[tuple[str, Prefix]] = []
    out: list[Overlap] = []
    truncated = False
    for ident, pref in ordered:
        active = [(i, p) for (i, p) in active if p.end >= pref.start]
        for other_id, other in active:
            a, b = sorted((other_id, ident))
            out.append(Overlap(a, b, max(other.start, pref.start), min(other.end, pref.end)))
            if len(out) >= cap:
                truncated = True
                break
        if truncated:
            break
        active.append((ident, pref))
    out.sort(key=lambda o: (o.a, o.b))
    return out, truncated


# ---- address planning ---------------------------------------------------------

PRIVATE_RANGES = (
    ("10.0.0.0/8", "RFC 1918"),
    ("172.16.0.0/12", "RFC 1918"),
    ("192.168.0.0/16", "RFC 1918"),
    ("100.64.0.0/10", "RFC 6598 shared address space"),
)


def private_range_of(prefix: Prefix) -> str | None:
    """Name of the private range that fully contains ``prefix``, or None."""
    for text, label in PRIVATE_RANGES:
        outer = parse_prefix(text).prefix
        assert outer is not None
        if contains(outer, prefix):
            return f"{text} ({label})"
    return None


def prefix_from_ints(start: int, length: int) -> Prefix:
    size = 1 << (32 - length)
    return Prefix(f"{int_to_ip(start)}/{length}", start, start + size - 1, length)


def free_blocks(outer: Prefix, used: list[Prefix], limit: int = 64) -> list[Prefix]:
    """Maximal aligned CIDR blocks inside ``outer`` that no ``used`` prefix touches.

    Used prefixes may overlap or fall partly outside ``outer``; only the part inside counts.
    The result is sorted by address and capped at ``limit`` blocks.
    """
    intervals = sorted((max(p.start, outer.start), min(p.end, outer.end)) for p in used
                       if p.end >= outer.start and p.start <= outer.end)
    gaps: list[tuple[int, int]] = []
    cursor = outer.start
    for s, e in intervals:
        if s > cursor:
            gaps.append((cursor, s - 1))
        cursor = max(cursor, e + 1)
    if cursor <= outer.end:
        gaps.append((cursor, outer.end))
    out: list[Prefix] = []
    for s, e in gaps:
        while s <= e and len(out) < limit:
            # Largest aligned block that starts at s and fits before e.
            length = 32
            while length > outer.length:
                bigger = length - 1
                size = 1 << (32 - bigger)
                if s % size == 0 and s + size - 1 <= e:
                    length = bigger
                else:
                    break
            block = prefix_from_ints(s, length)
            out.append(block)
            s = block.end + 1
    return out


def next_free(outer: Prefix, used: list[Prefix], length: int) -> Prefix | None:
    """First aligned /length block inside ``outer`` that overlaps nothing in ``used``."""
    if length < outer.length or length > 32:
        return None
    size = 1 << (32 - length)
    for block in free_blocks(outer, used, limit=100_000):
        start = block.start + (-block.start % size)
        if start + size - 1 <= block.end:
            return prefix_from_ints(start, length)
    return None
