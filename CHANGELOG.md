# Changelog

## 1.0.0 (2026-12-18)

Built out from the beta to cover most of the design plan. See [docs/plan-coverage.md](docs/plan-coverage.md).

### Added

- **React studio** (React 19, TypeScript, React Flow) replacing the vanilla SVG canvas: palette with
  search and drag, containers, typed connectors with inline refusal reasons, inspector with typed
  property editors, CIDR size help and next-free-block suggestions, ingress and requirements editors,
  undo/redo, tidy layout, minimap, list view, graphite and ivory themes, and a tray with diagnostics,
  rules, failures, sweep, cost, export jobs and revisions.
- **10 new validation rules** (28 in total): provider prefix limits, private address space, route table
  rules, cross-network policy attachments, internet entry through a reviewed boundary, wide port ranges,
  undocumented ingress, zone-loss survival and shared single dependencies.
- **Suppressions** with a reason and an expiry date (SUP-001). Blockers can never be suppressed; expired
  and stale suppressions are reported.
- **Failure sweep** over every zone, region and shared component, with single points of failure.
- **Background jobs** in SQLite with leases, heartbeats, fencing, retries, idempotency keys and cancel,
  for exports, report bundles and sweeps.
- **Catalog pinning**: each revision keeps the catalog it was saved with; drift preview and explicit
  migration.
- **Reports**: Markdown and SVG alongside HTML; verifiable report bundles with a hashed manifest; design
  file export and import with fresh IDs.
- **Cost comparison** between revisions and rate-card age.
- **Operations**: `architekt doctor`, restore into an empty folder, schema 1 to 2 migration with an
  automatic backup, startup recovery, health endpoint with counts and disk.
- CLI commands: `seed`, `rules`, `sweep`, `diff`, `netplan`, `report`, `verify-bundle`, `import`,
  `cost-compare`, `restore`, `doctor`. The demo now has 9 steps.
- Samples: 9 design files (one with problems on purpose) and 2 usage files; 4 new templates (8 total).
- Dockerfile (non-root, health check), `compose.yaml` (loopback only, read-only root), Makefile, GitHub
  Actions CI, `scripts/demo.sh`, `scripts/bench.py`, generated rule reference.
- Tests: 100 to 284 Python tests (including Hypothesis property tests) plus 45 frontend tests.

### Fixed

- `architekt diff` crashed on two files (it expected stored revisions).
- A job with no result kept a raw `result_json` field in API responses.
- Worker timeouts now stop the tool's whole process group, not just the direct child.

## 0.1.0b1 (beta)

First runnable slice of the plan: typed design graph with canonical JSON and separate semantic and
layout hashes; pinned catalogs; 18 rules; k-of-n scenarios; Decimal cost ledger; deterministic `.tf.json`
compiler with structure check and optional offline OpenTofu; SQLite store with immutable revisions,
diff, restore, artifacts, notes and verified backups; vanilla JS studio; CLI demo.
