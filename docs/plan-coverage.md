# Plan coverage

How Architekt 1.0.0 maps to the 18 components of the design plan.
**Built** means working end to end with tests. **Partial** says what is missing. Nothing here runs
against a real cloud account.

| # | Component | Status | What is built | Not built |
|---|---|---|---|---|
| C01 | Project lifecycle | Built | Create from template or file, duplicate with ID remapping, archive and unarchive, delete with typed title confirmation, loopback session + CSRF | Rename in the studio (store supports it, no route) |
| C02 | Provider catalog | Built | Pinned AWS, Azure, Google Cloud and generic catalogs with digests; revisions pinned to their catalog; drift preview and explicit migration | Catalog packs downloaded or signed by a publisher |
| C03 | Typed graph | Built | Strict parse, six edge kinds, k-of-n requirements, scenarios, suppressions, semantic vs layout hash, hard size limits | |
| C04 | Design canvas | Built | React Flow canvas, palette with search, drag to add, containers, typed connectors with inline refusal reasons, inspector with typed inputs and CIDR help, undo/redo, tidy layout, minimap, list view, two themes | Grouping arbitrary nodes; viewport virtualisation beyond React Flow's own |
| C05 | Revisions | Built | Immutable revisions, optimistic concurrency (409 on stale head), semantic and layout diff, restore as new revision, notes | |
| C06–C08 | AWS, Azure, GCP profiles | Partial | Private networking for each: networks, subnets, route tables or firewalls, security policies, regions and zones, naming rules, prefix limits, reserved addresses | Compute, databases, load balancers and storage as exportable resources (they exist as concept kinds) |
| C09 | Address and topology checks | Built | CIDR syntax, containment, overlap with witness ranges, linked-network reuse, provider size limits, private ranges, route table rules, next-free-block suggestions | IPv6 |
| C10 | Security boundary review | Built | Ingress syntax, management ports from the internet, unrestricted ingress, missing policies, secrets in the model, cross-network attachments, internet entry through a reviewed boundary, wide port ranges, undocumented rules | Full policy simulation (allow/deny evaluation across layers) |
| C11 | Availability scenarios | Built | k-of-n over a topological order, UP/DOWN/UNKNOWN with root causes, capacity checks, sweep over every zone, region and shared component with single points of failure | Probabilistic availability; correlated failure libraries |
| C12 | Cost | Built | Decimal ledger, unit and currency checks, incomplete totals, rate-card age, line-by-line comparison of two revisions | Real price books, tiers, commitments, currency conversion |
| C13 | Validation engine | Built | 28 rules with PASS/FAIL/UNKNOWN/N/A/ERROR, severities, export gate, suppressions with reason and expiry that can never hide a blocker, generated rule reference | |
| C14 | Templates and examples | Built | 8 templates (3 providers + 2 concept designs), 9 sample design files, 2 usage files, `architekt seed` | |
| C15 | Typed compiler | Built | Deterministic `.tf.json` for the three providers' private networks, escaping, allowlisted references, manifest with source map, byte-identical rebuilds | Wider resource coverage |
| C16 | Schema validation worker | Partial | Bundle structure check; optional offline `tofu validate` with clean env, no credentials, `-backend=false`, local mirror, timeout that kills the process group; runs as a background job | VM or container isolation with CPU and memory caps; provider lock-file pinning |
| C17 | Reports and handoff | Partial | HTML report (strict CSP), Markdown, SVG diagram, design JSON, verifiable report bundle with hashed manifest, review notes | PDF export |
| C18 | Persistence and operations | Built | SQLite WAL, staging + atomic rename for artifacts, startup recovery, job leases with fencing and retries, verified backups, restore into an empty folder, schema migration with automatic backup, `architekt doctor`, health endpoint | Postgres and object storage for hosted use |

Cross-cutting items from the plan's work packages:

- **CI packaging (WP06):** GitHub Actions workflow for lint, tests on Python 3.11 to 3.13, demo and sample gates, studio smoke test, frontend tests and build, and a Docker build with a health check.
- **Accounts, sharing, audit log:** not built. Architekt is single-user and local by design ([ADR 0001](adr/0001-offline-and-loopback-only.md)).
- **Live cloud checks (CLOUD-LAB):** not built. They would need a sandbox account.
