# HTTP API

All routes are under `http://127.0.0.1:8750`. Open `/` first: it sets an HttpOnly, SameSite=Strict
session cookie and puts a CSRF token in a `<meta name="csrf-token">` tag. Every `/v1` call needs the
cookie; every POST also needs the `X-CSRF-Token` header. Requests with a foreign `Host` or `Origin`
get 403. Errors use one envelope: `{"error": {"code", "message", "request_id", ...}}`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness (no session needed) |
| GET | `/v1/health` | Schema, integrity, counts, jobs, disk |
| GET | `/v1/catalog`, `/v1/catalogs` | Current catalog; stored catalog digests |
| GET | `/v1/templates`, `/v1/rules`, `/v1/rate-card` | Templates, rule pack, sample rates |
| GET/POST | `/v1/projects` | List (`?archived=true`) or create (`title`, `template` or `graph`) |
| GET | `/v1/projects/{id}` | Project with head revision |
| POST | `/v1/projects/{id}/duplicate`, `/archive`, `/delete` | Lifecycle (`delete` needs `confirm_title`) |
| GET/POST | `/v1/projects/{id}/revisions` | History; save with `expected_head` (409 on conflict) |
| POST | `/v1/projects/{id}/restore` | Restore an old revision as a new one |
| GET | `/v1/projects/{id}/catalog-drift` | What would change on the current catalog |
| POST | `/v1/projects/{id}/migrate-catalog` | Save the head on the current catalog |
| GET | `/v1/revisions/{id}`, `/diff?against=` | Revision; semantic + layout diff |
| POST | `/v1/validate-draft` | Validate an unsaved graph |
| POST | `/v1/revisions/{id}/analyses` | `kind`: validation, scenarios or cost (with `assumptions`) |
| POST | `/v1/revisions/{id}/sweep` | Failure sweep (cached) |
| POST | `/v1/cost/compare` | Compare revisions `a` and `b` under one usage file |
| POST | `/v1/layout`, `/v1/netplan/suggest` | Auto-layout; next free CIDR block |
| POST | `/v1/revisions/{id}/exports` | Synchronous export (needs a validation id) |
| GET | `/v1/artifacts/{id}`, `/download`; POST `/validate` | Export artifacts |
| GET | `/v1/revisions/{id}/report`, `/report.md`, `/diagram.svg`, `/design` | Reports and design file |
| POST | `/v1/import` | Import a design document (raw JSON body) |
| GET/POST | `/v1/revisions/{id}/notes` | Review notes |
| POST | `/v1/jobs` | Queue `export`, `bundle` or `sweep` (`Idempotency-Key` header supported) |
| GET | `/v1/jobs`, `/v1/jobs/{id}`; POST `/cancel` | Job list, state, progress, cancel |
| GET | `/v1/bundles/{sha256}` | Download a report bundle |
