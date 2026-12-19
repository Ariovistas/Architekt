"""Pinned provider catalog.

The catalog is declarative JSON shipped with the package. It says, for each resource kind, which
properties it takes, where it may be placed, which relations it allows and whether it can be
exported as code. It is validated when loaded: a malformed or duplicate entry stops startup rather
than producing a half-understood model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources

from .canonical import digest, loads_strict
from .errors import CatalogError, InvalidInput

PROVIDER_FILES = ("aws", "azure", "gcp", "generic")
SCOPES = {"global", "regional", "zonal", "placeable"}
ROLES = {"network", "subnet", "route_table", "policy", "workload", "owner", "service", "external"}
PROPERTY_TYPES = {"region", "zone", "domain", "cidr", "string", "number", "ingress_rules"}
ADDRESS_MODES = {"space", "range", "container"}


@dataclass(frozen=True)
class PropertySpec:
    name: str
    type: str
    required: bool


@dataclass(frozen=True)
class KindSpec:
    kind: str
    provider: str
    label: str
    role: str
    scope: str
    export: str | None
    properties: dict[str, PropertySpec]
    parents: tuple[str, ...]
    parent_required: bool = False
    owner_required: bool = False
    address: str | None = None
    attaches_to: tuple[str, ...] = ()
    associates_with: tuple[str, ...] = ()
    owns: tuple[str, ...] = ()
    prefix_limits: tuple[int, int] | None = None
    reserved_addresses: int = 0
    description: str = ""
    reference: str = ""

    @property
    def exportable(self) -> bool:
        return self.export is not None


@dataclass
class Catalog:
    providers: dict[str, dict]
    kinds: dict[str, KindSpec]
    regions: dict[str, dict[str, tuple[str, ...]]]
    digest: str
    versions: dict[str, str] = field(default_factory=dict)

    def kind(self, name: str) -> KindSpec | None:
        return self.kinds.get(name)

    def region_known(self, provider: str, region: str) -> bool:
        return region in self.regions.get(provider, {})

    def zone_region(self, provider: str, zone: str) -> str | None:
        for region, zones in self.regions.get(provider, {}).items():
            if zone in zones:
                return region
        return None

    def zone_region_any(self, zone: str) -> str | None:
        """Region of a zone name in any provider's catalog (generic concepts use provider zone names)."""
        for provider in PROVIDER_FILES:
            if provider == "azure":
                continue  # Azure zones are "1", "2", "3" in every region, so they name no region
            region = self.zone_region(provider, zone)
            if region is not None:
                return region
        return None

    def summary(self) -> dict:
        out: dict = {"digest": self.digest, "providers": {}}
        for provider in PROVIDER_FILES:
            out["providers"][provider] = {
                "catalog_version": self.versions.get(provider),
                "regions": {r: list(z) for r, z in self.regions.get(provider, {}).items()},
                "kinds": [
                    {
                        "kind": spec.kind,
                        "label": spec.label,
                        "role": spec.role,
                        "scope": spec.scope,
                        "exportable": spec.exportable,
                        "export": spec.export,
                        "address": spec.address,
                        "attaches_to": list(spec.attaches_to),
                        "associates_with": list(spec.associates_with),
                        "owns": list(spec.owns),
                        "parent_required": spec.parent_required,
                        "owner_required": spec.owner_required,
                        "prefix_limits": list(spec.prefix_limits) if spec.prefix_limits else None,
                        "reserved_addresses": spec.reserved_addresses,
                        "description": spec.description,
                        "reference": spec.reference,
                        "parents": list(spec.parents),
                        "properties": {
                            p.name: {"type": p.type, "required": p.required} for p in spec.properties.values()
                        },
                    }
                    for spec in self.kinds.values()
                    if spec.provider == provider
                ],
            }
        return out


def _fail(msg: str) -> CatalogError:
    return CatalogError(msg)


def _parse_provider(doc: dict, expected: str) -> tuple[dict[str, KindSpec], dict[str, tuple[str, ...]]]:
    if doc.get("schema_version") != 1:
        raise _fail(f"{expected}: unsupported catalog schema_version {doc.get('schema_version')!r}")
    if doc.get("provider") != expected:
        raise _fail(f"{expected}: provider field says {doc.get('provider')!r}")
    regions_raw = doc.get("regions")
    if not isinstance(regions_raw, dict):
        raise _fail(f"{expected}: regions must be an object")
    regions: dict[str, tuple[str, ...]] = {}
    seen_zones: set[str] = set()
    for region, zones in regions_raw.items():
        if not isinstance(zones, list) or not all(isinstance(z, str) for z in zones):
            raise _fail(f"{expected}: zones of {region} must be a list of strings")
        for z in zones:
            if z in seen_zones and expected != "azure":
                raise _fail(f"{expected}: zone {z} listed twice")
            seen_zones.add(z)
        regions[region] = tuple(zones)
    kinds: dict[str, KindSpec] = {}
    for name, raw in doc.get("kinds", {}).items():
        if not name.startswith(expected + "."):
            raise _fail(f"{expected}: kind {name} must start with '{expected}.'")
        allowed_keys = {
            "label", "role", "scope", "export", "properties", "parents", "parent_required",
            "owner_required", "address", "attaches_to", "associates_with", "owns",
            "prefix_limits", "reserved_addresses", "description", "reference",
        }
        unknown = set(raw) - allowed_keys
        if unknown:
            raise _fail(f"{name}: unknown catalog fields {sorted(unknown)}")
        if raw.get("role") not in ROLES:
            raise _fail(f"{name}: bad role {raw.get('role')!r}")
        if raw.get("scope") not in SCOPES:
            raise _fail(f"{name}: bad scope {raw.get('scope')!r}")
        if raw.get("address") is not None and raw["address"] not in ADDRESS_MODES:
            raise _fail(f"{name}: bad address mode {raw['address']!r}")
        limits = raw.get("prefix_limits")
        if limits is not None:
            if (not isinstance(limits, list) or len(limits) != 2 or not all(isinstance(x, int) and not isinstance(x, bool)
                                                                            for x in limits)
                    or not 0 <= limits[0] <= limits[1] <= 32):
                raise _fail(f"{name}: prefix_limits must be [shortest, longest] prefix lengths between 0 and 32")
            if raw.get("address") is None:
                raise _fail(f"{name}: prefix_limits need an address mode")
        reserved = raw.get("reserved_addresses", 0)
        if isinstance(reserved, bool) or not isinstance(reserved, int) or not 0 <= reserved <= 16:
            raise _fail(f"{name}: reserved_addresses must be an integer from 0 to 16")
        props: dict[str, PropertySpec] = {}
        for pname, pspec in raw.get("properties", {}).items():
            if pspec.get("type") not in PROPERTY_TYPES:
                raise _fail(f"{name}.{pname}: bad property type {pspec.get('type')!r}")
            props[pname] = PropertySpec(pname, pspec["type"], bool(pspec.get("required", False)))
        kinds[name] = KindSpec(
            kind=name,
            provider=expected,
            label=raw["label"],
            role=raw["role"],
            scope=raw["scope"],
            export=raw.get("export"),
            properties=props,
            parents=tuple(raw.get("parents", [])),
            parent_required=bool(raw.get("parent_required", False)),
            owner_required=bool(raw.get("owner_required", False)),
            address=raw.get("address"),
            attaches_to=tuple(raw.get("attaches_to", [])),
            associates_with=tuple(raw.get("associates_with", [])),
            owns=tuple(raw.get("owns", [])),
            prefix_limits=tuple(limits) if limits is not None else None,
            reserved_addresses=reserved,
            description=str(raw.get("description", "")),
            reference=str(raw.get("reference", "")),
        )
    return kinds, regions


def build_catalog(docs: dict[str, dict]) -> Catalog:
    """Validate provider documents and build a catalog. Used by tests with hand-made documents."""
    kinds: dict[str, KindSpec] = {}
    regions: dict[str, dict[str, tuple[str, ...]]] = {}
    versions: dict[str, str] = {}
    for provider, doc in docs.items():
        pk, pr = _parse_provider(doc, provider)
        for k in pk:
            if k in kinds:
                raise _fail(f"duplicate kind {k}")
        kinds.update(pk)
        regions[provider] = pr
        versions[provider] = doc.get("catalog_version", "")
    # Cross-references must resolve inside the catalog.
    for spec in kinds.values():
        for ref in (*spec.parents, *spec.attaches_to, *spec.associates_with, *spec.owns):
            if ref not in kinds:
                raise _fail(f"{spec.kind} references unknown kind {ref}")
    return Catalog(providers=docs, kinds=kinds, regions=regions, digest=digest(docs), versions=versions)


@lru_cache(maxsize=1)
def load_catalog() -> Catalog:
    docs: dict[str, dict] = {}
    base = resources.files("architekt") / "catalog_data"
    for provider in PROVIDER_FILES:
        try:
            docs[provider] = loads_strict((base / f"{provider}.json").read_bytes())
        except InvalidInput as exc:
            raise _fail(f"{provider}.json: {exc.message}") from exc
    return build_catalog(docs)
