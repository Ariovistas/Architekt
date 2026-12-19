# ADR 0001: Offline and loopback-only

**Status:** accepted (0.1.0b1), kept for 1.0.0

## Context

The plan's full deployment uses cloud hosting, managed Postgres and a sandboxed worker. A portfolio
project should run on a laptop with one command, and a design tool that holds network layouts should
not leak them.

## Decision

Architekt makes no network calls. `architekt serve` binds to 127.0.0.1 and refuses other addresses
unless started from the container entrypoint, which compose publishes on the host's loopback only.
The API checks Host and Origin headers, needs a session cookie set by the page and a CSRF header for
every change.

## Consequences

- No user accounts, sharing or audit log. These are listed as not built in [plan-coverage.md](../plan-coverage.md).
- Prices are illustrative sample rates shipped with the package; the ledger reports their age and
  never fills a missing rate with zero.
- OpenTofu validation needs a local binary and a provider mirror the user prepares.
