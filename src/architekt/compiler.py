"""Typed infrastructure compiler: graph -> typed resource IR -> deterministic ``.tf.json``.

Safety properties:

* References are emitted only from typed ``Ref`` objects with allowlisted attributes. No input field
  is ever copied into an expression.
* Every literal string is escaped (``${`` -> ``$${`` and ``%{`` -> ``%%{``) so user text stays text.
* No data sources, provisioners, modules, backends or extra providers are ever emitted.
* Resource names come from the node's UUID, never from user labels.
* Identical inputs produce byte-identical files. The bundle is a review artifact, never applied.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass, field
from typing import Any

from .catalog import Catalog
from .errors import ExportBlocked
from .graph import Graph
from .validation import RULES, parse_ingress_rule, rules_digest

COMPILER_VERSION = "1.0.0"
REF_ATTRS = {"id", "name"}
VARIABLES = {"region", "project"}
PROVIDER_REQUIREMENTS = {
    "aws": {"aws": {"source": "hashicorp/aws", "version": ">= 5.0, < 7.0"}},
    "azure": {"azurerm": {"source": "hashicorp/azurerm", "version": ">= 3.0, < 5.0"}},
    "gcp": {"google": {"source": "hashicorp/google", "version": ">= 5.0, < 7.0"}},
}
PREFIX = {
    "aws_vpc": "vpc", "aws_subnet": "subnet", "aws_route_table": "rt", "aws_route_table_association": "rta",
    "aws_security_group": "sg", "azurerm_resource_group": "rg", "azurerm_virtual_network": "vnet",
    "azurerm_subnet": "subnet", "azurerm_network_security_group": "nsg", "azurerm_network_security_rule": "nsgrule",
    "azurerm_subnet_network_security_group_association": "nsgassoc", "google_compute_network": "net",
    "google_compute_subnetwork": "subnet", "google_compute_firewall": "fw",
}
ALLOWED_RESOURCE_TYPES = set(PREFIX)
ZIP_DATE = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class Ref:
    resource: Resource
    attr: str

    def render(self) -> str:
        if self.attr not in REF_ATTRS:
            raise ValueError(f"attribute {self.attr} is not allowlisted")
        return "${" + f"{self.resource.type}.{self.resource.name}.{self.attr}" + "}"


@dataclass(frozen=True)
class Var:
    name: str

    def render(self) -> str:
        if self.name not in VARIABLES:
            raise ValueError(f"variable {self.name} is not allowlisted")
        return "${var." + self.name + "}"


@dataclass
class Resource:
    type: str
    origin: str  # node or edge UUID
    key: str = ""  # disambiguates several resources from one origin
    attrs: dict[str, Any] = field(default_factory=dict)
    name: str = ""

    @property
    def address(self) -> str:
        return f"{self.type}.{self.name}"


def escape_literal(text: str) -> str:
    return text.replace("${", "$${").replace("%{", "%%{")


def _render(value: Any) -> Any:
    if isinstance(value, (Ref, Var)):
        return value.render()
    if isinstance(value, str):
        return escape_literal(value)
    if isinstance(value, dict):
        return {escape_literal(k): _render(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_render(v) for v in value]
    if value is None or isinstance(value, (bool, int)):
        return value
    raise TypeError(f"cannot render {type(value).__name__}")


def _refs(value: Any) -> list[Ref]:
    if isinstance(value, Ref):
        return [value]
    if isinstance(value, dict):
        return [r for v in value.values() for r in _refs(v)]
    if isinstance(value, list):
        return [r for v in value for r in _refs(v)]
    return []


def assign_names(resources: list[Resource]) -> None:
    """Stable names: kind prefix + shortest unique UUID fragment (8, 12, 16 then 32 hex chars)."""
    for length in (8, 12, 16, 32):
        names = {}
        for r in resources:
            frag = r.origin.replace("-", "")[:length]
            names[id(r)] = f"{PREFIX[r.type]}_{frag}" + (f"_{r.key}" if r.key else "")
        addresses = [f"{r.type}.{names[id(r)]}" for r in resources]
        if len(set(addresses)) == len(addresses) or length == 32:
            for r in resources:
                r.name = names[id(r)]
            if len(set(addresses)) != len(addresses):
                raise ExportBlocked("resource names collide", ["two resources map to the same address"])
            return


def _tags(node) -> dict:
    return {"Name": node.name, "architekt-node": node.id}


def _aws_ingress(parsed: dict) -> dict:
    proto = {"tcp": "tcp", "udp": "udp", "icmp": "icmp", "all": "-1"}[parsed["protocol"]]
    lo, hi = parsed["ports"]
    if parsed["protocol"] == "icmp":
        lo, hi = -1, -1
    elif parsed["protocol"] == "all":
        lo, hi = 0, 0
    return {
        "cidr_blocks": [parsed["source"].text], "description": parsed["description"], "from_port": lo,
        "to_port": hi, "protocol": proto, "ipv6_cidr_blocks": [], "prefix_list_ids": [],
        "security_groups": [], "self": False,
    }


def _ports_str(parsed: dict) -> str:
    lo, hi = parsed["ports"]
    if (lo, hi) == (0, 65535):
        return "*"
    return str(lo) if lo == hi else f"{lo}-{hi}"


def lower(graph: Graph, catalog: Catalog, provider: str) -> tuple[list[Resource], dict, dict]:
    """Return (resources, provider block, variables)."""
    res: list[Resource] = []
    by_node: dict[str, Resource] = {}
    nodes = graph.nodes

    def add(r: Resource) -> Resource:
        res.append(r)
        return r

    def of_kind(kind: str) -> list[str]:
        return sorted(n for n in nodes if nodes[n].kind == kind)

    variables: dict = {}
    provider_block: dict = {}
    if provider == "aws":
        regions = sorted({nodes[n].properties["region"] for n in of_kind("aws.vpc")})
        if len(regions) != 1:
            raise ExportBlocked("one AWS module covers one region", [f"VPC regions: {', '.join(regions) or 'none'}"])
        variables["region"] = {"type": "string", "default": regions[0], "description": "AWS region modelled in Architekt"}
        provider_block = {"aws": {"region": Var("region")}}
        for n in of_kind("aws.vpc"):
            node = nodes[n]
            by_node[n] = add(Resource("aws_vpc", n, attrs={"cidr_block": node.properties["cidr"], "enable_dns_support": True,
                                                          "enable_dns_hostnames": True, "tags": _tags(node)}))
        for n in of_kind("aws.subnet"):
            node = nodes[n]
            by_node[n] = add(Resource("aws_subnet", n, attrs={
                "vpc_id": Ref(by_node[graph.parent[n]], "id"), "cidr_block": node.properties["cidr"],
                "availability_zone": node.properties["zone"], "map_public_ip_on_launch": False, "tags": _tags(node)}))
        for n in of_kind("aws.route_table"):
            node = nodes[n]
            by_node[n] = add(Resource("aws_route_table", n, attrs={"vpc_id": Ref(by_node[graph.parent[n]], "id"), "tags": _tags(node)}))
        for e in sorted(graph.edges_of("associates"), key=lambda e: e.id):
            add(Resource("aws_route_table_association", e.id, attrs={
                "subnet_id": Ref(by_node[e.target], "id"), "route_table_id": Ref(by_node[e.source], "id")}))
        for n in of_kind("aws.security_group"):
            node = nodes[n]
            rules = [parse_ingress_rule(r)[0] for r in node.properties.get("ingress") or []]
            by_node[n] = add(Resource("aws_security_group", n, attrs={
                "name": node.name, "description": "Managed by Architekt (private ingress only)",
                "vpc_id": Ref(by_node[graph.parent[n]], "id"), "ingress": [_aws_ingress(r) for r in rules],
                "tags": _tags(node)}))
    elif provider == "azure":
        provider_block = {"azurerm": {"features": {}}}
        for n in of_kind("azure.resource_group"):
            node = nodes[n]
            by_node[n] = add(Resource("azurerm_resource_group", n, attrs={"name": node.name, "location": node.properties["region"]}))
        for n in of_kind("azure.vnet"):
            node = nodes[n]
            by_node[n] = add(Resource("azurerm_virtual_network", n, attrs={
                "name": node.name, "location": node.properties["region"],
                "resource_group_name": Ref(by_node[graph.owner[n]], "name"),
                "address_space": [node.properties["cidr"]], "tags": {"architekt-node": node.id}}))
        for n in of_kind("azure.subnet"):
            node = nodes[n]
            vnet = graph.parent[n]
            by_node[n] = add(Resource("azurerm_subnet", n, attrs={
                "name": node.name, "resource_group_name": Ref(by_node[graph.owner[vnet]], "name"),
                "virtual_network_name": Ref(by_node[vnet], "name"), "address_prefixes": [node.properties["cidr"]]}))
        for n in of_kind("azure.nsg"):
            node = nodes[n]
            rg = by_node[graph.owner[n]]
            nsg = by_node[n] = add(Resource("azurerm_network_security_group", n, attrs={
                "name": node.name, "location": node.properties["region"], "resource_group_name": Ref(rg, "name"),
                "tags": {"architekt-node": node.id}}))
            for i, raw in enumerate(node.properties.get("ingress") or []):
                parsed = parse_ingress_rule(raw)[0]
                proto = {"tcp": "Tcp", "udp": "Udp", "icmp": "Icmp", "all": "*"}[parsed["protocol"]]
                add(Resource("azurerm_network_security_rule", n, key=f"r{i + 1}", attrs={
                    "name": f"architekt-allow-{i + 1}", "priority": 100 + 10 * i, "direction": "Inbound",
                    "access": "Allow", "protocol": proto, "source_port_range": "*",
                    "destination_port_range": _ports_str(parsed), "source_address_prefix": parsed["source"].text,
                    "destination_address_prefix": "VirtualNetwork", "description": parsed["description"],
                    "resource_group_name": Ref(rg, "name"), "network_security_group_name": Ref(nsg, "name")}))
        for e in sorted(graph.edges_of("attaches"), key=lambda e: e.id):
            if nodes[e.source].kind == "azure.nsg" and nodes[e.target].kind == "azure.subnet":
                add(Resource("azurerm_subnet_network_security_group_association", e.id, attrs={
                    "subnet_id": Ref(by_node[e.target], "id"), "network_security_group_id": Ref(by_node[e.source], "id")}))
    elif provider == "gcp":
        regions = sorted({nodes[n].properties["region"] for n in of_kind("gcp.subnetwork")})
        variables["project"] = {"type": "string", "description": "Google Cloud project ID (required, never guessed)"}
        variables["region"] = {"type": "string", "default": regions[0] if regions else "us-central1",
                               "description": "Default region for the provider; subnetworks set their own"}
        provider_block = {"google": {"project": Var("project"), "region": Var("region")}}
        for n in of_kind("gcp.network"):
            node = nodes[n]
            by_node[n] = add(Resource("google_compute_network", n, attrs={
                "name": node.name, "auto_create_subnetworks": False, "routing_mode": "REGIONAL",
                "description": f"Managed by Architekt ({node.id})"}))
        for n in of_kind("gcp.subnetwork"):
            node = nodes[n]
            by_node[n] = add(Resource("google_compute_subnetwork", n, attrs={
                "name": node.name, "ip_cidr_range": node.properties["cidr"], "region": node.properties["region"],
                "network": Ref(by_node[graph.parent[n]], "id"), "private_ip_google_access": True}))
        for n in of_kind("gcp.firewall"):
            node = nodes[n]
            for i, raw in enumerate(node.properties.get("ingress") or []):
                parsed = parse_ingress_rule(raw)[0]
                allow: dict = {"protocol": parsed["protocol"]}
                if parsed["protocol"] in ("tcp", "udp") and parsed["ports"] != (0, 65535):
                    allow["ports"] = [_ports_str(parsed)]
                add(Resource("google_compute_firewall", n, key=f"r{i + 1}", attrs={
                    "name": f"{node.name}-{i + 1}", "network": Ref(by_node[graph.parent[n]], "name"),
                    "direction": "INGRESS", "source_ranges": [parsed["source"].text], "allow": [allow],
                    "description": parsed["description"] or f"Managed by Architekt ({node.id})"}))
    else:
        raise ExportBlocked("unsupported provider", [f"no export profile for {provider}"])
    return res, provider_block, variables


def _order(resources: list[Resource]) -> list[str]:
    """Topological order of resources by reference; a cycle blocks export."""
    deps = {r.address: sorted({ref.resource.address for ref in _refs(r.attrs)}) for r in resources}
    order, temp, done = [], set(), set()

    def visit(a: str) -> None:
        if a in done:
            return
        if a in temp:
            raise ExportBlocked("reference cycle in generated resources", [a])
        temp.add(a)
        for d in deps[a]:
            visit(d)
        temp.discard(a)
        done.add(a)
        order.append(a)

    for a in sorted(deps):
        visit(a)
    return order


def _readme(provider: str, resources: list[Resource], semantic_hash: str) -> str:
    lines = [
        "# Generated network module",
        "",
        f"Generated by Architekt {COMPILER_VERSION} from design `{semantic_hash[:16]}` for **{provider}**.",
        "",
        "This is a review artifact. Architekt has not applied it and holds no cloud credentials.",
        "Schema validation (if it was run) does not prove that an account can deploy it: quotas,",
        "permissions and regional availability are outside its scope.",
        "",
        "To review it with your own toolchain:",
        "",
        "```",
        "tofu init -backend=false",
        "tofu validate",
        "```",
        "",
        "Resources:",
        "",
    ]
    lines += [f"- `{r.address}`" for r in sorted(resources, key=lambda r: r.address)]
    return "\n".join(lines) + "\n"


def compile_module(graph: Graph, catalog: Catalog, validation_report: dict) -> dict:
    """Compile a validated graph. Returns {'files': {name: bytes}, 'manifest': dict}."""
    reasons = []
    if validation_report.get("semantic_hash") != graph.semantic_hash():
        reasons.append("validation is stale: it was run on a different version of the design")
    if validation_report.get("catalog_digest") != catalog.digest:
        reasons.append("validation used a different catalog")
    if validation_report.get("rules_digest") != rules_digest(RULES):
        reasons.append("validation used a different rule set")
    export = validation_report.get("export", {})
    if not export.get("eligible"):
        reasons.extend(export.get("reasons") or ["design is not eligible for export"])
    if reasons:
        raise ExportBlocked("export blocked", reasons)
    provider = export["provider"]
    resources, provider_block, variables = lower(graph, catalog, provider)
    assign_names(resources)
    order = _order(resources)
    for r in resources:
        if r.type not in ALLOWED_RESOURCE_TYPES:
            raise ExportBlocked("disallowed resource type", [r.type])
    blocks: dict[str, dict] = {}
    for r in sorted(resources, key=lambda r: r.address):
        blocks.setdefault(r.type, {})[r.name] = _render(r.attrs)
    doc: dict = {
        "terraform": {"required_providers": PROVIDER_REQUIREMENTS[provider]},
        "provider": _render(provider_block),
        "resource": blocks,
    }
    if variables:
        doc["variable"] = _render(variables)
    main = (json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    readme = _readme(provider, resources, graph.semantic_hash()).encode("utf-8")
    source_map: dict[str, list[str]] = {}
    for r in resources:
        source_map.setdefault(r.origin, []).append(r.address)
    manifest = {
        "generator": "architekt",
        "compiler_version": COMPILER_VERSION,
        "provider": provider,
        "semantic_hash": graph.semantic_hash(),
        "catalog_digest": catalog.digest,
        "rules_digest": rules_digest(RULES),
        "files": {
            "README.md": hashlib.sha256(readme).hexdigest(),
            "main.tf.json": hashlib.sha256(main).hexdigest(),
        },
        "source_map": [
            {"origin": o, "name": graph.nodes[o].name if o in graph.nodes else None, "addresses": sorted(a)}
            for o, a in sorted(source_map.items())
        ],
        "resource_order": order,
        "status": "generated; not applied; schema validation recorded separately",
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
    return {"files": {"README.md": readme, "main.tf.json": main, "manifest.json": manifest_bytes}, "manifest": manifest}


def bundle_zip(files: dict[str, bytes]) -> bytes:
    """Deterministic ZIP: fixed timestamps, sorted entries, fixed permissions."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[name])
    return buf.getvalue()
