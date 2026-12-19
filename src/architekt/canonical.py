"""Strict JSON loading and canonical serialisation.

* Duplicate keys, NaN and Infinity are rejected (they make hashes ambiguous).
* Canonical form sorts object keys and uses compact separators, so the same model
  always produces the same bytes and the same SHA-256 digest.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

from .errors import InvalidInput

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 32


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise InvalidInput(f"duplicate key {key!r}", code="duplicate_key")
        out[key] = value
    return out


def _reject_constant(name: str) -> Any:
    raise InvalidInput(f"non-finite number {name} is not allowed", code="non_finite_number")


def _check_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise InvalidInput(f"document nested deeper than {MAX_DEPTH} levels", code="too_deep")
    if isinstance(value, dict):
        for v in value.values():
            _check_depth(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _check_depth(v, depth + 1)


def loads_strict(text: str | bytes) -> Any:
    """Parse JSON with size, depth, duplicate-key and non-finite checks."""
    if isinstance(text, bytes):
        if len(text) > MAX_DOCUMENT_BYTES:
            raise InvalidInput("document larger than 5 MB", code="too_large")
        text = text.decode("utf-8")
    elif len(text.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise InvalidInput("document larger than 5 MB", code="too_large")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
            parse_float=Decimal,
        )
    except json.JSONDecodeError as exc:
        raise InvalidInput(f"not valid JSON: {exc.msg} at line {exc.lineno}", code="bad_json") from exc
    _check_depth(value)
    return value


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        # Decimals are encoded as strings so no precision is lost and no float sneaks in.
        return str(value)
    raise TypeError(f"cannot serialise {type(value).__name__}")


def canonical_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_default)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_dumps(value).encode("utf-8")).hexdigest()


def pretty_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, default=_default) + "\n"
