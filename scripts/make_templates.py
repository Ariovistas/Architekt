"""Regenerate the starter templates in src/architekt/templates_data/.

IDs are UUIDv5 values derived from readable names, so the templates are stable across runs.
Run:  python scripts/make_templates.py
"""

import json
import uuid
from pathlib import Path

NS = uuid.UUID("6f1c2b8e-1c55-4d2a-9a52-6a3c0b4a7e10")
OUT = Path(__file__).resolve().parent.parent / "src" / "architekt" / "templates_data"


def uid(template, name):
    return str(uuid.uuid5(NS, f"{template}/{name}"))


def build(tid, title, description, provider, nodes, edges, positions, requirements=(), scenarios=(), exportable=True):
    def n(key, kind, name, props):
        return {"id": uid(tid, key), "kind": kind, "name": name, "properties": props}

    graph = {
        "schema_version": 1,
        "nodes": [n(*x) for x in nodes],
        "edges": [{"id": uid(tid, f"e:{e[0]}:{e[1]}:{e[2]}"), "kind": e[0], "source": uid(tid, e[1]),
                   "target": uid(tid, e[2]), "properties": e[3] if len(e) > 3 else {}} for e in edges],
        "requirements": [
            {"id": uid(tid, f"r:{node}:{'-'.join(m)}"), "node": uid(tid, node), "members": [uid(tid, x) for x in m], "k": k, **extra}
            for node, m, k, extra in requirements
        ],
        "scenarios": [
            {"id": uid(tid, f"s:{name}"), "name": name, "removed_domains": list(domains), "removed_nodes": [uid(tid, x) for x in rn]}
            for name, domains, rn in scenarios
        ],
    }
    layout = {"positions": {uid(tid, k): {"x": x, "y": y} for k, (x, y) in positions.items()}}
    doc = {"id": tid, "title": title, "description": description, "provider": provider,
           "exportable": exportable, "graph": graph, "layout": layout}
    (OUT / f"{tid}.json").write_text(json.dumps(doc, indent=2) + "\n")


OUT.mkdir(parents=True, exist_ok=True)

build(
    "aws-private-network", "AWS private network",
    "A VPC with two private subnets in different zones, a route table and an HTTPS-only security group.",
    "aws",
    [
        ("vpc", "aws.vpc", "core-vpc", {"region": "us-east-1", "cidr": "10.20.0.0/16", "min_zones": 2}),
        ("subnet-a", "aws.subnet", "app-a", {"zone": "us-east-1a", "cidr": "10.20.1.0/24"}),
        ("subnet-b", "aws.subnet", "app-b", {"zone": "us-east-1b", "cidr": "10.20.2.0/24"}),
        ("rt", "aws.route_table", "private-rt", {}),
        ("sg", "aws.security_group", "app-sg", {"ingress": [
            {"source": "10.20.0.0/16", "protocol": "tcp", "port": 443, "description": "HTTPS inside the VPC"}]}),
    ],
    [("contains", "vpc", "subnet-a"), ("contains", "vpc", "subnet-b"), ("contains", "vpc", "rt"),
     ("contains", "vpc", "sg"), ("associates", "rt", "subnet-a"), ("associates", "rt", "subnet-b")],
    {"vpc": (60, 40), "subnet-a": (60, 200), "subnet-b": (300, 200), "rt": (540, 200), "sg": (540, 40)},
)

build(
    "azure-private-network", "Azure private network",
    "A resource group, a virtual network with app and data subnets, and an NSG attached to both.",
    "azure",
    [
        ("rg", "azure.resource_group", "rg-architekt-demo", {"region": "westeurope"}),
        ("vnet", "azure.vnet", "vnet-core", {"region": "westeurope", "cidr": "10.30.0.0/16"}),
        ("snet-app", "azure.subnet", "snet-app", {"cidr": "10.30.1.0/24"}),
        ("snet-data", "azure.subnet", "snet-data", {"cidr": "10.30.2.0/24"}),
        ("nsg", "azure.nsg", "nsg-private", {"region": "westeurope", "ingress": [
            {"source": "10.30.0.0/16", "protocol": "tcp", "port": 443, "description": "HTTPS inside the VNet"}]}),
    ],
    [("owns", "rg", "vnet"), ("owns", "rg", "nsg"), ("contains", "vnet", "snet-app"), ("contains", "vnet", "snet-data"),
     ("attaches", "nsg", "snet-app"), ("attaches", "nsg", "snet-data")],
    {"rg": (60, 40), "vnet": (300, 40), "snet-app": (180, 200), "snet-data": (420, 200), "nsg": (600, 40)},
)

build(
    "gcp-private-network", "Google Cloud private network",
    "A global custom-mode VPC with subnetworks in two regions and an internal-only firewall rule set.",
    "gcp",
    [
        ("net", "gcp.network", "core-net", {}),
        ("sub-us", "gcp.subnetwork", "app-us", {"region": "us-central1", "cidr": "10.40.1.0/24"}),
        ("sub-eu", "gcp.subnetwork", "app-eu", {"region": "europe-west1", "cidr": "10.40.2.0/24"}),
        ("fw", "gcp.firewall", "allow-internal", {"ingress": [
            {"source": "10.40.0.0/16", "protocol": "tcp", "port": 443, "description": "HTTPS between subnetworks"},
            {"source": "10.40.0.0/16", "protocol": "icmp", "description": "Ping between subnetworks"}]}),
    ],
    [("contains", "net", "sub-us"), ("contains", "net", "sub-eu"), ("contains", "net", "fw")],
    {"net": (60, 40), "sub-us": (60, 200), "sub-eu": (300, 200), "fw": (300, 40)},
)

build(
    "conceptual-redundant-service", "Redundant service (concept)",
    "Two app replicas in different zones behind a load balancer, both using one database in zone A. "
    "Shows why redundancy needs independent dependencies. Concept only: not exportable as code.",
    "generic",
    [
        ("checkout", "generic.service_group", "checkout", {}),
        ("lb", "generic.load_balancer", "edge-lb", {}),
        ("app-1", "generic.service", "app-1", {"zone": "us-east-1a", "capacity_units": 50}),
        ("app-2", "generic.service", "app-2", {"zone": "us-east-1b", "capacity_units": 50}),
        ("db", "generic.database", "orders-db", {"zone": "us-east-1a"}),
    ],
    [("traffic", "lb", "app-1"), ("traffic", "lb", "app-2"), ("traffic", "app-1", "db"), ("traffic", "app-2", "db")],
    {"checkout": (300, 20), "lb": (300, 140), "app-1": (160, 280), "app-2": (440, 280), "db": (300, 420)},
    requirements=[
        ("checkout", ["lb"], 1, {}),
        ("checkout", ["app-1", "app-2"], 1, {"capacity_needed": 80, "routing": "load_balanced"}),
        ("app-1", ["db"], 1, {}),
        ("app-2", ["db"], 1, {}),
    ],
    scenarios=[("Lose zone us-east-1a", ["us-east-1a"], []), ("Lose zone us-east-1b", ["us-east-1b"], [])],
    exportable=False,
)
build(
    "aws-three-tier", "AWS three-tier network",
    "Web, app and data subnets in two zones, separate public and private route tables, and security groups "
    "that only allow each tier to reach the next one.",
    "aws",
    [
        ("vpc", "aws.vpc", "shop-vpc", {"region": "eu-west-1", "cidr": "10.50.0.0/16", "min_zones": 2}),
        ("web-a", "aws.subnet", "web-a", {"zone": "eu-west-1a", "cidr": "10.50.0.0/24"}),
        ("web-b", "aws.subnet", "web-b", {"zone": "eu-west-1b", "cidr": "10.50.1.0/24"}),
        ("app-a", "aws.subnet", "app-a", {"zone": "eu-west-1a", "cidr": "10.50.10.0/24"}),
        ("app-b", "aws.subnet", "app-b", {"zone": "eu-west-1b", "cidr": "10.50.11.0/24"}),
        ("data-a", "aws.subnet", "data-a", {"zone": "eu-west-1a", "cidr": "10.50.20.0/24"}),
        ("data-b", "aws.subnet", "data-b", {"zone": "eu-west-1b", "cidr": "10.50.21.0/24"}),
        ("rt-public", "aws.route_table", "public-rt", {}),
        ("rt-private", "aws.route_table", "private-rt", {}),
        ("sg-web", "aws.security_group", "web-sg", {"ingress": [
            {"source": "10.50.0.0/16", "protocol": "tcp", "port": 443, "description": "HTTPS from the load balancer range"}]}),
        ("sg-app", "aws.security_group", "app-sg", {"ingress": [
            {"source": "10.50.0.0/23", "protocol": "tcp", "port": 8080, "description": "App port from the web tier"}]}),
        ("sg-data", "aws.security_group", "data-sg", {"ingress": [
            {"source": "10.50.10.0/23", "protocol": "tcp", "port": 5432, "description": "PostgreSQL from the app tier"}]}),
    ],
    [("contains", "vpc", x) for x in ("web-a", "web-b", "app-a", "app-b", "data-a", "data-b", "rt-public",
                                      "rt-private", "sg-web", "sg-app", "sg-data")]
    + [("associates", "rt-public", "web-a"), ("associates", "rt-public", "web-b")]
    + [("associates", "rt-private", x) for x in ("app-a", "app-b", "data-a", "data-b")],
    {"vpc": (40, 40), "web-a": (64, 80), "web-b": (288, 80), "app-a": (64, 168), "app-b": (288, 168),
     "data-a": (64, 256), "data-b": (288, 256), "rt-public": (512, 80), "rt-private": (512, 168),
     "sg-web": (736, 80), "sg-app": (736, 168), "sg-data": (736, 256)},
)

build(
    "azure-app-data", "Azure app and data tiers",
    "A resource group, a VNet with app and data subnets, and one NSG per tier so the data tier only accepts "
    "database traffic from the app subnet.",
    "azure",
    [
        ("rg", "azure.resource_group", "rg-shop-prod", {"region": "northeurope"}),
        ("vnet", "azure.vnet", "vnet-shop", {"region": "northeurope", "cidr": "10.60.0.0/16"}),
        ("snet-app", "azure.subnet", "snet-app", {"cidr": "10.60.1.0/24"}),
        ("snet-data", "azure.subnet", "snet-data", {"cidr": "10.60.2.0/24"}),
        ("nsg-app", "azure.nsg", "nsg-app", {"region": "northeurope", "ingress": [
            {"source": "10.60.0.0/16", "protocol": "tcp", "port": 443, "description": "HTTPS inside the VNet"}]}),
        ("nsg-data", "azure.nsg", "nsg-data", {"region": "northeurope", "ingress": [
            {"source": "10.60.1.0/24", "protocol": "tcp", "port": 1433, "description": "SQL from the app subnet only"}]}),
    ],
    [("owns", "rg", "vnet"), ("owns", "rg", "nsg-app"), ("owns", "rg", "nsg-data"),
     ("contains", "vnet", "snet-app"), ("contains", "vnet", "snet-data"),
     ("attaches", "nsg-app", "snet-app"), ("attaches", "nsg-data", "snet-data")],
    {"rg": (40, 40), "vnet": (40, 160), "snet-app": (64, 200), "snet-data": (288, 200),
     "nsg-app": (560, 160), "nsg-data": (560, 260)},
)

build(
    "gcp-multi-region", "Google Cloud multi-region network",
    "One global VPC with subnetworks in three regions, an internal HTTPS rule and a narrow health-check rule.",
    "gcp",
    [
        ("net", "gcp.network", "global-net", {}),
        ("sub-us", "gcp.subnetwork", "svc-us-east", {"region": "us-east1", "cidr": "10.70.1.0/24"}),
        ("sub-eu", "gcp.subnetwork", "svc-eu-west", {"region": "europe-west4", "cidr": "10.70.2.0/24"}),
        ("sub-us-c", "gcp.subnetwork", "svc-us-central", {"region": "us-central1", "cidr": "10.70.3.0/24"}),
        ("fw-internal", "gcp.firewall", "allow-internal-https", {"ingress": [
            {"source": "10.70.0.0/16", "protocol": "tcp", "port": 443, "description": "HTTPS between regions"}]}),
        ("fw-health", "gcp.firewall", "allow-health-checks", {"ingress": [
            {"source": "10.70.0.0/16", "protocol": "tcp", "port": 8081, "description": "Health-check port only"}]}),
    ],
    [("contains", "net", x) for x in ("sub-us", "sub-eu", "sub-us-c", "fw-internal", "fw-health")],
    {"net": (40, 40), "sub-us": (64, 80), "sub-eu": (288, 80), "sub-us-c": (512, 80),
     "fw-internal": (64, 168), "fw-health": (288, 168)},
)

build(
    "conceptual-resilient-service", "Resilient service (concept)",
    "The redundant service with its single points of failure fixed: two load balancers, a database "
    "replica in the second zone, and internet traffic that declares its protocol and port. "
    "Concept only: not exportable as code.",
    "generic",
    [
        ("internet", "generic.internet", "internet", {}),
        ("checkout", "generic.service_group", "checkout", {"region": "us-east-1"}),
        ("lb-a", "generic.load_balancer", "edge-lb-a", {"zone": "us-east-1a"}),
        ("lb-b", "generic.load_balancer", "edge-lb-b", {"zone": "us-east-1b"}),
        ("app-1", "generic.service", "app-1", {"zone": "us-east-1a", "capacity_units": 50}),
        ("app-2", "generic.service", "app-2", {"zone": "us-east-1b", "capacity_units": 50}),
        ("app-3", "generic.service", "app-3", {"zone": "us-east-1c", "capacity_units": 50}),
        ("db-a", "generic.database", "orders-db-a", {"zone": "us-east-1a"}),
        ("db-b", "generic.database", "orders-db-b", {"zone": "us-east-1b"}),
    ],
    [("traffic", "internet", "lb-a", {"protocol": "tcp", "port": 443}),
     ("traffic", "internet", "lb-b", {"protocol": "tcp", "port": 443}),
     ("traffic", "lb-a", "app-1"), ("traffic", "lb-a", "app-2"), ("traffic", "lb-a", "app-3"),
     ("traffic", "lb-b", "app-1"), ("traffic", "lb-b", "app-2"), ("traffic", "lb-b", "app-3"),
     ("traffic", "app-1", "db-a"), ("traffic", "app-2", "db-a"), ("traffic", "app-3", "db-a"),
     ("traffic", "app-1", "db-b"), ("traffic", "app-2", "db-b"), ("traffic", "app-3", "db-b")],
    {"internet": (380, 0), "checkout": (380, 100), "lb-a": (240, 200), "lb-b": (520, 200),
     "app-1": (100, 320), "app-2": (380, 320), "app-3": (660, 320), "db-a": (240, 440), "db-b": (520, 440)},
    requirements=[
        ("checkout", ["lb-a", "lb-b"], 1, {}),
        ("checkout", ["app-1", "app-2", "app-3"], 2, {"capacity_needed": 80, "routing": "load_balanced"}),
        ("app-1", ["db-a", "db-b"], 1, {}),
        ("app-2", ["db-a", "db-b"], 1, {}),
        ("app-3", ["db-a", "db-b"], 1, {}),
    ],
    scenarios=[("Lose zone us-east-1a", ["us-east-1a"], []), ("Lose zone us-east-1b", ["us-east-1b"], []),
               ("Lose the primary database", [], ["db-a"])],
    exportable=False,
)
print("templates written to", OUT)
