# Security

Architekt is a local, single-user design tool. It has no user accounts. Do not expose it to a network.

## Reporting

Please open a private security advisory on the GitHub repository, or an issue without exploit details
asking for a contact. This is a portfolio project maintained on a best-effort basis.

## Model

- **Loopback only.** `architekt serve` binds to 127.0.0.1 and refuses other addresses. The container
  entrypoint is the one exception: it listens on 0.0.0.0 inside the container, and `compose.yaml`
  publishes the port on the host's 127.0.0.1 only. `ARCHITEKT_ALLOWED_HOSTS` adds Host names.
- **Host, Origin, session and CSRF.** A foreign `Host` or `Origin` header gets 403 (blocks DNS
  rebinding and cross-site requests). The page sets an HttpOnly, SameSite=Strict session cookie; every
  `/v1` call needs it, and every change also needs the `X-CSRF-Token` header from the page.
- **Strict input.** Duplicate JSON keys, NaN or Infinity, floats in graph or money fields, deep nesting,
  unknown fields and bodies over 5 MB are rejected. Imported designs are fully validated, limited to
  2 MB and get fresh IDs.
- **No code execution from designs.** Names are escaped (`${` becomes `$${`, `%{` becomes `%%{`) before
  they reach Terraform JSON. References only go through a typed allowlist.
- **Bundles are checked, never trusted.** Module zips must contain exactly the allowlisted files with
  matching hashes and no `provisioner`, `module`, `data`, `backend`, `locals`, `output` or similar
  blocks. Report bundles are verified against their manifest; unsafe paths, unlisted files, oversize
  contents and damaged zips are reported, never raised.
- **OpenTofu is optional and offline.** It only runs when `ARCHITEKT_TOFU` and
  `ARCHITEKT_PROVIDER_MIRROR` are set, with a clean environment, no cloud credentials, `-backend=false`,
  a local plugin directory, and a timeout that kills the tool's whole process group. Architekt never
  runs `plan` or `apply`.
- **Reports** are static HTML with `default-src 'none'`, escaped text and trusted SVG shapes; Markdown
  escapes every control character in user text.
- **Static files** are served from a list built from the packaged folder, never from the request path.
- **Container:** non-root user (uid 10001), read-only root filesystem, all capabilities dropped,
  `no-new-privileges`, data in a named volume.
- **No network calls.** Nothing contacts a cloud provider, a price API or a telemetry service.
- **No secrets in designs.** SEC-005 blocks export when a property looks like a credential.

## Not covered

User accounts, multi-user access, an audit log, signed artifacts, and a VM- or container-isolated
validation worker with CPU and memory limits.
