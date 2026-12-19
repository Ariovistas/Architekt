# ADR 0002: Semantic hash separate from layout

**Status:** accepted

## Context

People move boxes all the time. If moving a box changed the design's identity, every cached
validation, scenario run and export would be invalidated by cosmetic edits, and exports would not be
reproducible.

## Decision

A revision stores two hashes: the semantic hash of the canonical graph (nodes, edges, requirements,
scenarios, suppressions, with list order normalised) and a layout hash of positions. Analyses and
artifacts are keyed by the semantic hash plus the engine digest. Suppressions are omitted from the
canonical form when empty, so designs from before suppressions existed keep their hashes.

## Consequences

- A layout-only save reuses every analysis and export.
- The diff view reports semantic changes and moved components separately.
- Imported designs get fresh IDs, so their semantic hash differs from the source; the bundle and import
  record the source hash for traceability.
