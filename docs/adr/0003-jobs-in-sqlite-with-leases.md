# ADR 0003: Background jobs in SQLite with leases and fencing

**Status:** accepted (1.0.0)

## Context

Exports, report bundles and failure sweeps can take seconds. The plan calls for a job queue with
retries and cancel. A separate broker would break the one-command setup.

## Decision

Jobs are rows in the same SQLite database. A runner thread claims the oldest queued job with a lease,
renews it with heartbeats from cooperative checkpoints, and publishes the result only if it still owns
the lease (fencing). Expired leases go back to the queue until `max_attempts`, then the job is marked
interrupted. Submissions carry an optional idempotency key; the same key and input return the existing
job. Cancel sets a flag the next checkpoint turns into a clean stop.

## Consequences

- A restart never loses a queued job, and a stuck worker cannot overwrite a newer result.
- One process runs jobs. Scaling out would need a real queue, which the plan's cloud deployment has.
- Tests cover lease expiry, fencing, retries, cancel and idempotency without sleeps longer than a second.
