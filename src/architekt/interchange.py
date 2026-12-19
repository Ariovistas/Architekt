"""Portable design documents and verifiable report bundles.

A design document is plain JSON (format ``architekt.design/v1``) holding the graph, the layout and
provenance. Importing one is treated as hostile input: strict JSON, size and depth limits, the full
graph parser, fresh IDs, and nothing executable.

A report bundle is a deterministic zip with the HTML report, a Markdown report, a standalone SVG,
the design document, the validation result and a SHA-256 manifest. ``verify_bundle`` re-hashes
every member and reports tampering.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
import zlib

from .canonical import canonical_dumps, loads_strict, pretty_dumps
from .catalog import Catalog
from .errors import InvalidInput
from .graph import parse_graph, parse_layout
from .templates import remap_ids

FORMAT = "architekt.design/v1"
BUNDLE_FORMAT = "architekt.report-bundle/v1"
MAX_IMPORT_BYTES = 2 * 1024 * 1024
ZIP_DATE = (1980, 1, 1, 0, 0, 0)
BUNDLE_FILES = ("report.html", "report.md", "diagram.svg", "design.json", "validation.json")


def export_design(project: dict, revision: dict, catalog_digest: str) -> dict:
    return {
        "format": FORMAT,
        "title": project["title"],
        "revision": {"id": revision["id"], "seq": revision["seq"], "semantic_hash": revision["semantic_hash"],
                     "catalog_digest": catalog_digest},
        "graph": revision["graph"],
        "layout": revision["layout"],
    }


def parse_design(data: bytes | str | dict, catalog: Catalog) -> dict:
    """Parse and check an imported design document. Returns title, graph doc (fresh IDs) and layout."""
    if isinstance(data, (bytes, str)):
        raw = data.encode() if isinstance(data, str) else data
        if len(raw) > MAX_IMPORT_BYTES:
            raise InvalidInput(f"design document is larger than {MAX_IMPORT_BYTES // 1024} KiB", code="too_large")
        doc = loads_strict(raw)
    else:
        doc = data
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise InvalidInput(f"not an Architekt design document (expected format {FORMAT!r})", path="$.format")
    extra = set(doc) - {"format", "title", "revision", "graph", "layout"}
    if extra:
        raise InvalidInput(f"unexpected fields: {sorted(extra)}", path="$")
    title = doc.get("title")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise InvalidInput("title must be 1-120 characters", path="$.title")
    if not isinstance(doc.get("graph"), dict):
        raise InvalidInput("graph must be an object", path="$.graph")
    graph = parse_graph(doc["graph"], catalog)          # full validation before remapping
    layout = parse_layout(doc.get("layout"), graph)
    gdoc, layout = remap_ids(graph.to_dict(), layout)
    graph = parse_graph(gdoc, catalog)
    return {"title": title.strip(), "graph": graph.to_dict(), "layout": parse_layout(layout, graph),
            "source_hash": (doc.get("revision") or {}).get("semantic_hash")}


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name])
    return buf.getvalue()


def build_bundle(members: dict[str, str | bytes], identity: dict) -> bytes:
    files = {k: (v.encode() if isinstance(v, str) else v) for k, v in members.items()}
    missing = set(BUNDLE_FILES) - set(files)
    if missing:
        raise ValueError(f"bundle is missing {sorted(missing)}")
    manifest = {
        "format": BUNDLE_FORMAT,
        "identity": identity,
        "files": {name: {"sha256": hashlib.sha256(files[name]).hexdigest(), "bytes": len(files[name])}
                  for name in sorted(files)},
    }
    files["manifest.json"] = pretty_dumps(manifest).encode()
    return _zip(files)


def verify_bundle(data: bytes) -> dict:
    """Never raises on hostile input: any damage is reported as a problem."""
    try:
        return _verify(data)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError, InvalidInput) as exc:
        return {"ok": False, "problems": [f"bundle is damaged: {exc}"], "identity": {}, "files": []}


def _verify(data: bytes) -> dict:
    problems: list[str] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return {"ok": False, "problems": ["not a zip file"], "identity": {}, "files": []}
    with zf:
        names = zf.namelist()
        if len(names) != len(set(names)):
            problems.append("duplicate member names")
        for n in names:
            if n.startswith("/") or ".." in n.split("/") or "\\" in n:
                problems.append(f"unsafe member path {n!r}")
        if "manifest.json" not in names:
            return {"ok": False, "problems": problems + ["manifest.json is missing"], "identity": {}, "files": []}
        total = sum(i.file_size for i in zf.infolist())
        if total > 50 * 1024 * 1024:
            return {"ok": False, "problems": problems + ["bundle expands to more than 50 MiB"], "identity": {}, "files": []}
        try:
            manifest = loads_strict(zf.read("manifest.json"))
        except InvalidInput as exc:
            return {"ok": False, "problems": problems + [f"manifest is not valid JSON: {exc}"], "identity": {}, "files": []}
        if manifest.get("format") != BUNDLE_FORMAT:
            problems.append("manifest format is not " + BUNDLE_FORMAT)
        listed = manifest.get("files") or {}
        for name, meta in sorted(listed.items()):
            if name not in names:
                problems.append(f"{name} is listed but missing")
                continue
            body = zf.read(name)
            if hashlib.sha256(body).hexdigest() != meta.get("sha256"):
                problems.append(f"{name} does not match its recorded hash")
        for name in names:
            if name != "manifest.json" and name not in listed:
                problems.append(f"{name} is not listed in the manifest")
        identity = manifest.get("identity", {})
        if not problems and "design.json" in names:
            design = loads_strict(zf.read("design.json"))
            if design.get("revision", {}).get("semantic_hash") != identity.get("semantic_hash"):
                problems.append("design.json does not match the manifest identity")
    return {"ok": not problems, "problems": problems, "identity": manifest.get("identity", {}) if not problems else {},
            "files": sorted(listed) if not problems else []}


def canonical_validation(result: dict) -> str:
    return canonical_dumps(result)
