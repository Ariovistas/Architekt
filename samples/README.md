# Sample data

Everything here is made up for the demo. Addresses come from private ranges (10.x) and the
rates in the default rate card are fictional.

| File | What it shows |
|---|---|
| `designs/aws-private-network.design.json` | A small VPC with two subnets, a route table and a security group. Exports cleanly. |
| `designs/aws-three-tier.design.json` | Web, app and data tiers across two zones with three security groups. |
| `designs/azure-app-data.design.json`, `designs/azure-private-network.design.json` | The same ideas on Azure (resource group, VNet, subnets, NSGs). |
| `designs/gcp-multi-region.design.json`, `designs/gcp-private-network.design.json` | A global VPC with regional subnets and firewall rules. |
| `designs/conceptual-redundant-service.design.json` | A concept design with two app servers that both lean on one database and one load balancer. The sweep finds both single points of failure. |
| `designs/conceptual-resilient-service.design.json` | The fixed version: paired load balancers and databases, three app servers with 2-of-3 capacity. No single points of failure. |
| `designs/needs-review.design.json` | The three-tier design with review mistakes added on purpose: overlapping subnets, SSH open to the internet and a wide port range. |
| `usage/checkout-month.json`, `usage/checkout-peak.json` | Usage assumptions for the cost ledger (normal and peak month) for the concept designs. |

Try them:

```bash
architekt seed --data ./studio-data            # one project per template in the studio
architekt import samples/designs/needs-review.design.json --data ./studio-data
architekt validate samples/designs/needs-review.design.json   # exits non-zero: 2 blockers
architekt sweep samples/designs/conceptual-redundant-service.design.json
architekt cost samples/designs/conceptual-redundant-service.design.json --assumptions samples/usage/checkout-peak.json
```

`scripts/make_samples.py` regenerates the design files from the templates.
