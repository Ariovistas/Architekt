# User guide

## Start

```bash
pip install -e ".[dev]"
architekt seed --data ~/.architekt     # one sample project per template
architekt serve                        # http://127.0.0.1:8750/
```

Or with Docker: `docker compose up --build`, then open http://127.0.0.1:8750/. Data lives in the
`architekt-data` volume and samples are seeded on first start.

## The studio

![Studio](images/studio-network-export.png)

- **Top bar:** project picker, New (from a template or an imported design file), Undo and Redo, Tidy
  (deterministic auto-layout), Save revision (Ctrl+S), List view, theme switch and keyboard help.
- **Palette (left):** search the pinned catalog; click to add inside the selected container, or drag
  onto the canvas. Concept kinds (EC2 instance, storage, services, databases) can be reasoned about but
  are not exported.
- **Canvas:** containers hold their children. Draw a connector from one handle to another; the edge kind
  is inferred from the catalog, and an edge the catalog does not allow is refused with the reason.
- **Inspector (right):** typed properties for the selection. Region and zone come from the catalog and
  the parent; a CIDR field shows the size, usable addresses and the provider's allowed range, and
  **Suggest** fills in the next free block inside the parent network. Security groups get an ingress
  rule editor. Services get a requirements editor (k of n members, capacity).
- **Tray (bottom):**
  - **Diagnostics:** live findings for the draft, filtered by severity; click one to select its nodes.
  - **Rules:** every rule with its status on this design.
  - **Failures:** run the design's scenarios and see what goes down and why.
  - **Sweep:** lose every zone, region and shared component in turn; lists single points of failure.
  - **Cost:** paste usage assumptions, estimate, and compare with another revision.
  - **Export:** background jobs for the `.tf.json` module, a report bundle and a sweep, with progress
    and cancel; links to the HTML report, Markdown, SVG diagram and design file.
  - **Revisions:** history, semantic diff against the head, restore, and review notes.

## Accepting a risk

Warnings and info findings can be accepted. In Diagnostics choose **Accept risk...**, give a reason
(at least 8 characters) and an expiry date (90 days by default). The suppression is saved with the
design and the finding shows as ACCEPTED. Blockers cannot be accepted. When the date passes, or the
finding goes away, SUP-001 tells you so.

## Command line

| Command | What it does | Exit codes |
|---|---|---|
| `architekt demo` | The plan's first slice end to end, plus sweep, suppression and bundles | 0 |
| `architekt seed --data DIR` | One sample project per template (idempotent) | 0 |
| `architekt validate FILE [--json]` | Findings and export eligibility | 1 if anything blocks export |
| `architekt scenarios FILE` | Run the design's failure scenarios | 0 |
| `architekt sweep FILE [--fail-on-spof]` | Single points of failure | 4 with `--fail-on-spof` and a SPOF |
| `architekt netplan FILE --network NAME [--prefix 24]` | Next free block and free space | 5 if the network is full |
| `architekt cost FILE --assumptions USAGE` | Estimate with illustrative rates | 3 if incomplete |
| `architekt cost-compare A B --assumptions USAGE` | Line-by-line cost difference | 0 |
| `architekt diff A B` | Semantic diff of two designs | 0 |
| `architekt export FILE --out DIR` | Write `main.tf.json`, README and manifest | 1 if blocked |
| `architekt report FILE --out DIR` | HTML, Markdown, SVG and a verifiable bundle | 0 |
| `architekt verify-bundle ZIP` | Check a bundle against its manifest | 1 if damaged |
| `architekt import FILE --data DIR` | Import a design document as a new project | 0 |
| `architekt rules [--json]` | The rule pack | 0 |
| `architekt templates [--write ID]` | List or print templates | 0 |
| `architekt backup DEST --data DIR` / `verify-backup DEST` / `restore DEST TARGET` | Backups | non-zero on failure |
| `architekt doctor --data DIR` | Integrity, disk, catalogs, interrupted jobs | 1 on problems |

`FILE` can be a bare graph, a template or a design document (`*.design.json`).

## Files

- **Design document** (`architekt.design/v1`): title, revision identity, graph and layout. Import gives
  every node a fresh ID.
- **Usage assumptions:** see `samples/usage/`. Quantities are decimal strings; a line names a node,
  category, SKU, count, quantity and unit.
- **Report bundle:** `report.html`, `report.md`, `diagram.svg`, `design.json`, `validation.json` and a
  `manifest.json` with the SHA-256 of each file and the revision, catalog and rules identity.

## Optional OpenTofu validation

Architekt never downloads providers. Install OpenTofu and prepare a provider mirror yourself, then set
`ARCHITEKT_TOFU`, `ARCHITEKT_PROVIDER_MIRROR` and optionally `ARCHITEKT_TOFU_TIMEOUT` (seconds, 1 to
600). Exports then run `init -backend=false` and `validate -json` in a scratch folder with a clean
environment. Architekt never runs `plan` or `apply`.
