# Architecture

Architekt is one Python package with a React studio built into it. Everything runs on your machine:
SQLite for state, a local folder for artifacts, a background job runner in the same process, and no
network calls to any cloud, price API or telemetry service.

```mermaid
flowchart LR
  subgraph Browser
    UI["React studio<br/>(React Flow canvas, inspector, tray)"]
  end
  subgraph "architekt serve (127.0.0.1)"
    API["api.py<br/>FastAPI, session cookie, CSRF,<br/>Host/Origin checks, strict JSON"]
    SVC["service.py<br/>Studio facade"]
    JOBS["jobs.py<br/>JobRunner: leases, heartbeats,<br/>fencing, retries, cancel"]
  end
  CLI["cli.py<br/>architekt ..."] --> SVC
  UI -- "/v1 JSON" --> API --> SVC
  API --> JOBS --> SVC
  SVC --> G["graph.py + canonical.py<br/>typed graph, semantic hash"]
  SVC --> V["validation.py<br/>28 rules + suppressions"]
  SVC --> S["scenarios.py<br/>k-of-n, sweep"]
  SVC --> C["cost.py<br/>Decimal ledger"]
  SVC --> X["compiler.py + worker.py<br/>.tf.json, structure check,<br/>optional offline OpenTofu"]
  SVC --> R["report.py + interchange.py<br/>HTML/MD/SVG, design files,<br/>verifiable bundles"]
  SVC --> ST[("store.py<br/>SQLite WAL: projects, revisions,<br/>analyses, artifacts, catalogs, jobs")]
  V & S & C & X --> CAT["catalog.py<br/>pinned provider catalogs"]
```

## Modules

| Module | Job |
|---|---|
| `canonical.py` | Strict JSON in (no duplicate keys, NaN, Infinity, floats for money, deep nesting, oversize bodies); canonical JSON and SHA-256 out. |
| `catalog.py`, `catalog_data/` | Pinned AWS, Azure, Google Cloud and generic catalogs: kinds, properties, allowed parents and attachments, prefix limits, reserved addresses, docs links. A catalog has a digest; every revision records the digest it was saved with. |
| `graph.py` | Parses and normalises a design (nodes, edges, requirements, scenarios, suppressions). Rejects dangling references, bad edge kinds and out-of-limit sizes. Semantic hash is separate from the layout hash, so moving a box never changes validation or code. |
| `netmath.py` | IPv4 prefixes as integer intervals, overlap sweep with witness ranges, free-block search for address planning. |
| `validation.py` | 28 rules in families (CAT, PROP, REL, NET, ROUTE, PLACE, NAME, SEC, DEP, RES) plus SUP-001 for suppressions. A rule crash becomes ERROR for that rule only. Rule metadata feeds `architekt rules`, `/v1/rules` and [rules.md](rules.md). |
| `scenarios.py` | k-of-n availability over a topological order with UP, DOWN and UNKNOWN, root causes, capacity behind load balancers, and a sweep over every zone, region and shared component. |
| `cost.py`, `rates_data/` | Decimal ledger against a rate card. Missing rates, unit or currency mismatches make the estimate incomplete; they are never zero. Rate-card age is reported. Line-by-line comparison of two estimates. |
| `compiler.py` | Lowers a validated graph to typed resources and deterministic `.tf.json` with a manifest and source map. User text is escaped; references only go through an allowlist. |
| `worker.py` | Bundle structure check (allowlisted files and blocks, hashes) and optional offline `tofu validate` in its own process group with a timeout. |
| `layout.py` | Deterministic auto-layout: containers sized from their children, roots wrapped in rows. |
| `interchange.py` | Design export/import (`architekt.design/v1`, fresh IDs on import) and report bundles with a hashed manifest. `verify_bundle` never raises on hostile zips. |
| `report.py` | Static HTML report (strict CSP), Markdown with escaped user text, SVG diagram coloured by worst finding. |
| `store.py` | SQLite in WAL mode. Immutable revisions with optimistic concurrency, analyses keyed by input and engine digest, artifacts on disk with hashes, notes, pinned catalogs, the job queue, health, backups with manifests, restore into an empty folder, and the schema 1 to 2 migration (backup first, always). |
| `jobs.py` | Background runner. Jobs are rows, so a restart never loses one. A worker claims a job with a lease, renews it with heartbeats and publishes its result fenced by the lease owner. Expired leases are requeued until `max_attempts`, then marked interrupted. Cancel is cooperative through checkpoints. |
| `service.py` | The `Studio` facade that the API, CLI and jobs share. |
| `api.py` | FastAPI app, loopback only, session cookie plus CSRF header, Host and Origin checks, static files from an allowlist built from the packaged folder. |
| `cli.py` | `architekt` command: demo, serve, seed, validate, scenarios, sweep, cost, cost-compare, export, report, verify-bundle, diff, netplan, import, rules, templates, backup, verify-backup, restore, doctor. |
| `frontend/` | React 19 + TypeScript + React Flow studio. `npm run build` writes into `src/architekt/static`, so `pip install` ships a working UI without Node. |

## Rules the code follows

1. A result is tied to the exact revision and engine digest it came from. Export needs a validation of that exact saved revision.
2. Anything Architekt cannot decide is UNKNOWN, and UNKNOWN never counts as safe.
3. Money is Decimal end to end. A line without a usable rate makes the estimate incomplete.
4. Generated code only references what the compiler declared. User text is escaped before it reaches Terraform JSON, HTML, Markdown or SVG.
5. A revision keeps the catalog it was saved with. Moving to a newer catalog is an explicit, previewed migration that creates a new revision.
6. Nothing makes network calls.

## Data flow for an export

1. The studio saves a revision: the graph is parsed, canonicalised and hashed; the revision is stored with the current catalog digest.
2. Validation runs on that revision (cached by semantic hash and engine digest).
3. An export job is queued with an idempotency key. The runner claims it, compiles the module, writes the zip atomically, records the artifact and runs the structure check (and OpenTofu if configured).
4. The studio polls `/v1/jobs`, shows progress and links the zip. The same design always produces the same bytes.

## Design decisions

See [docs/adr](adr/) for the reasoning behind the main choices.
