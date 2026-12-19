# Testing

```bash
pytest -q                         # 284 Python tests, about 10 seconds
ruff check src tests scripts
cd frontend && npm test           # 45 vitest tests (model and API client)
bash scripts/demo.sh              # CLI walkthrough over the samples
python scripts/bench.py --quick   # engine timings
```

| File | Tests | What it covers |
|---|---:|---|
| `test_canonical_graph.py` | 16 | Strict JSON (duplicate keys, NaN, floats, depth), graph rejections, hashes |
| `test_netmath.py` | 5 | Brute-force oracle for CIDR overlaps and witness ranges |
| `test_properties.py` | 9 | Hypothesis: prefix round trips, host-bit suggestions, free blocks are disjoint, aligned and complete, next-free is first, overlap sweep equals brute force, canonical JSON is stable, hashes ignore key and list order |
| `test_validation.py` | 15 | Rule families of the original pack, ERROR on crash, determinism |
| `test_rules_v1.py` | 49 | NET-005/006, ROUTE-001/002, SEC-006 to 009, RES-001/002, suppressions (accepted, expired, stale, blocker refused, wrong node), rule metadata |
| `test_scenarios_cost.py` | 38 | Recursive oracle for k-of-n, capacity, sweep, Decimal cost cases, incomplete totals, comparisons |
| `test_compiler_worker.py` | 8 | Byte-identical exports, injection escaping, tampered module bundles, fake OpenTofu |
| `test_store_service.py` | 9 | Revision conflicts, restore, backups |
| `test_catalog_pinning.py` | 10 | Revisions keep their catalog, drift preview, migration, bad catalogs |
| `test_jobs.py` | 24 | Queue: idempotency, leases, expiry, fencing, heartbeats, retries, cancel; runner end to end |
| `test_interchange_reports.py` | 34 | Design import/export with hostile documents, deterministic bundles, six kinds of tampering, random bytes, swapped designs, layout determinism, Markdown/HTML/SVG escaping, process-group kill on timeout |
| `test_migration_golden.py` | 14 | Schema 1 to 2 migration with backup, future schema refused, golden summaries for every template and the needs-review sample |
| `test_api.py` | 6 | Session, CSRF, Host and Origin checks, static allowlist, full flow |
| `test_api_v1.py` | 18 | Every 1.0 route, including background jobs through the real runner |
| `test_cli.py`, `test_cli_v1.py` | 29 | Every command and its exit codes against the shipped samples |

The studio itself was driven in a real browser engine (Qt WebEngine under Xvfb) by
`scripts/screenshots.py`, which clicks through diagnostics, sweep, cost, export jobs, revisions and the
theme switch, fails on any console error or CSP violation, and writes the images in `docs/images/`.
