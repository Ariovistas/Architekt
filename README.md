# Architekt

![CI](https://img.shields.io/badge/CI-GitHub_Actions-2088FF?logo=githubactions&logoColor=white) ![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white) ![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black) ![Tests](https://img.shields.io/badge/tests-284_%2B_45-2ea44f) ![License: MIT](https://img.shields.io/badge/license-MIT-blue)

**An offline studio for designing cloud networks that are checked as you draw them.**

Lay out VPCs, subnets, route tables and firewall rules for AWS, Azure or Google Cloud. Architekt tells
you what is wrong while you work (overlapping address ranges, a subnet outside its network, SSH open to
the internet, a "redundant" pair that shares one database), shows what survives the loss of each zone,
region or component, estimates cost without pretending missing prices are zero, and exports a
byte-for-byte reproducible OpenTofu/Terraform JSON module for review.

Nothing is deployed and nothing talks to a cloud. It is a design and review tool that runs on your
machine.

![Architekt studio: concept design with diagnostics](docs/images/studio-concept-diagnostics.png)

## Highlights

- **28 deterministic checks** across addressing, routing, placement, naming, security boundaries,
  dependencies and resilience. Each reports PASS, FAIL, UNKNOWN or NOT_APPLICABLE; UNKNOWN is never
  treated as safe. CIDR overlaps come with the exact shared range. [Rule reference](docs/rules.md).
- **Failure analysis.** Scenarios walk k-of-n requirements and mark every component UP, DOWN or UNKNOWN
  with the root cause. The sweep removes every zone, region and shared component in turn and lists the
  single points of failure.
- **Honest cost.** Decimal arithmetic against a rate card; a missing rate, unit or currency mismatch
  makes the estimate *incomplete*, never zero. Compare two revisions line by line.
- **Reproducible export.** Private networks compile to `main.tf.json` with a manifest and source map.
  Same design, same bytes. A structure checker rejects provisioners, modules, data sources and unknown
  references; optional offline `tofu validate`.
- **Revisions you can trust.** Immutable revisions with conflict detection, semantic diff separate from
  layout moves, restore, review notes, and catalogs pinned per revision with a previewed migration.
- **Background jobs** for exports, report bundles and sweeps, with progress, cancel, retries and
  idempotency, stored in SQLite so a restart never loses one.
- **Verifiable reports.** HTML, Markdown and SVG plus a report bundle whose manifest hashes every file;
  `architekt verify-bundle` spots a single flipped byte.
- **Accept a risk, on the record.** Warnings can be suppressed with a reason and an expiry date;
  blockers never can.

## Architecture

```mermaid
flowchart LR
  UI["React studio<br/>React Flow canvas"] -- "/v1 JSON<br/>session + CSRF" --> API["FastAPI<br/>127.0.0.1 only"]
  CLI["architekt CLI"] --> SVC
  API --> SVC["Studio service"]
  API --> JOBS["Job runner<br/>leases, retries, cancel"] --> SVC
  SVC --> ENG["Engines<br/>graph · 28 rules · scenarios + sweep<br/>cost ledger · compiler · reports"]
  ENG --> CAT["Pinned catalogs<br/>AWS · Azure · GCP · generic"]
  SVC --> DB[("SQLite WAL<br/>revisions · analyses · artifacts<br/>catalogs · jobs")]
```

More in [docs/architecture.md](docs/architecture.md) and the [design decisions](docs/adr/).

## Quick start

Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
architekt seed --data ~/.architekt                     # 8 sample projects
architekt serve                                        # open http://127.0.0.1:8750/
```

The built studio ships inside the package, so Node is only needed to change the frontend.

### With Docker

```bash
docker compose up --build                              # http://127.0.0.1:8750/
```

The container runs as a non-root user with a read-only root filesystem, seeds the samples on first start
and keeps data in a named volume. The port is published on 127.0.0.1 only.

## Demo

```bash
architekt demo                  # the plan's first slice end to end, about a second
bash scripts/demo.sh            # a 9-step tour of the CLI over the shipped samples
```

`architekt demo` creates an AWS VPC, breaks it, fixes it, exports it, then analyses a concept design:

```
2. Introduce an overlap: move app-b into app-a's range (10.20.1.128/25)
  1 blocker(s), 0 warning(s); rules: FAIL 1, NOT_APPLICABLE 8, PASS 19
  [FAIL] NET-003: app-b (10.20.1.128/25) overlaps app-a (10.20.1.0/24) in core-vpc; shared addresses 10.20.1.128 - 10.20.1.255
      fix: Give each subnet its own non-overlapping range.
   Export blocked: 1 blocking diagnostic(s) must be fixed first

5. Export a deterministic .tf.json module and check it
   7 resources, sha256 c769fc5b5fff5bb4...
   structure: STRUCTURE_VALID; OpenTofu schema: NOT_RUN (ARCHITEKT_TOFU is not set; no OpenTofu binary configured)
   rebuilt byte-identical: True

6. Concept design: zone-loss scenarios and a cost estimate
  [FAIL] RES-002: checkout: its redundant members (app-1, app-2) all need orders-db, so losing orders-db takes them all down together
  Scenario: Lose zone us-east-1a
    DOWN    checkout: needs 1 of 2 (app-1, app-2) but only 0 up
    DOWN    orders-db: it is in zone us-east-1a, which the scenario removes
  Known subtotal: 374.40 USD per month, INCOMPLETE (1 line(s) unpriced)

7. Sweep every zone, region and shared component for single points of failure
  single points of failure: edge-lb (takes down checkout), orders-db (takes down app-1, app-2, checkout)

9. Reports: HTML, Markdown, SVG and a verifiable bundle; design round trip
   bundle verified: True (5 files + manifest)
   one flipped byte detected: True
```

Two app replicas in different zones look redundant, but both need one database in zone A, so losing
zone A (or the database) takes the whole service down. That is what the scenario engine is for.

## Screenshots

| Failure sweep | Cost estimate |
|---|---|
| ![Sweep](docs/images/studio-failure-sweep.png) | ![Cost](docs/images/studio-cost.png) |
| **Network design and export job** | **Revisions (ivory theme)** |
| ![Export](docs/images/studio-network-export.png) | ![Revisions](docs/images/studio-ivory-revisions.png) |

Screenshots are taken by `scripts/screenshots.py`, which drives the real studio in a browser engine and
fails on any console error or Content-Security-Policy violation.

## Command line

```bash
architekt validate samples/designs/needs-review.design.json        # exit 1: 2 blockers, 2 warnings
architekt sweep samples/designs/conceptual-redundant-service.design.json --fail-on-spof   # exit 4
architekt netplan samples/designs/aws-three-tier.design.json --network shop-vpc   # next free /24
architekt cost samples/designs/conceptual-redundant-service.design.json --assumptions samples/usage/checkout-peak.json
architekt diff samples/designs/aws-three-tier.design.json samples/designs/needs-review.design.json
architekt report samples/designs/aws-three-tier.design.json --out ./report && architekt verify-bundle ./report/report-bundle.zip
architekt export samples/designs/aws-private-network.design.json --out ./module
```

Every command, its options and exit codes: [docs/user-guide.md](docs/user-guide.md#command-line).
The HTTP API: [docs/api.md](docs/api.md).

## Performance

![Engine time vs design size](docs/images/bench.svg)

At the 500-node graph limit, validation with all 28 rules takes about 20 ms and the full failure sweep
about 1.4 s (it runs as a background job). Overlap search handles 60,000 prefixes in under 40 ms.
Details and method: [docs/benchmarks.md](docs/benchmarks.md).

## Development

```bash
make dev          # Python dev extras + frontend packages
make test lint    # 284 tests, ruff
make ui-test ui   # 45 vitest tests, typecheck, rebuild the studio into src/architekt/static
make bench        # regenerate docs/benchmarks.md
```

What the tests cover: [docs/testing.md](docs/testing.md). CI runs lint, tests on Python 3.11 to 3.13,
the demo and sample gates, a studio smoke test, the frontend build and a Docker build with a health
check.

## Project layout

```
src/architekt/     engines, store, API, CLI; static/ holds the built studio
frontend/          React + TypeScript + React Flow source
samples/           9 design files and 2 usage files
scripts/           demo, benchmarks, screenshots, sample and doc generators, container entrypoint
docs/              architecture, user guide, API, rules, plan coverage, benchmarks, ADRs
tests/             284 pytest tests including Hypothesis property tests
```

## Scope

Architekt is the design plan built as a local tool. 13 of the plan's 18
components are built end to end; the other 5 are partial (the three provider profiles cover private
networking only, the validation worker is not VM-isolated, and there is no PDF report). There are no user accounts and no live cloud checks by
design. The full map is in [docs/plan-coverage.md](docs/plan-coverage.md). Prices in the bundled rate
card are illustrative sample numbers, not real prices.

Security model: [SECURITY.md](SECURITY.md). Changes: [CHANGELOG.md](CHANGELOG.md).

## License

MIT. See [LICENSE](LICENSE).

---

Part of [my software portfolio](https://ariovistas.github.io): projects across AI, security, cloud, DevOps, backend and web.
