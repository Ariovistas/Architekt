"""Generated-bundle validation.

Two separate checks, reported separately:

1. **Structure check (always runs, offline).** Re-verifies the bundle's file hashes against its
   manifest, accepts only the three generated file names, and walks ``main.tf.json`` to confirm it
   contains only allowlisted resource types, no modules, data sources, provisioners or backends,
   and no expression other than references to resources in the same module or the allowlisted
   variables.
2. **OpenTofu schema validation (optional).** Runs only when ``ARCHITEKT_TOFU`` points to an
   ``tofu`` binary *and* ``ARCHITEKT_PROVIDER_MIRROR`` points to a local provider mirror. It runs
   ``init -backend=false`` from the mirror and ``validate -json`` in a scratch directory with a
   clean environment, no credentials and a timeout. Architekt never downloads tools or providers.
   Otherwise the status is NOT_RUN, never PASS.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import zipfile
from typing import Any

from .compiler import ALLOWED_RESOURCE_TYPES

ALLOWED_FILES = {"README.md", "main.tf.json", "manifest.json"}
MAX_FILE_BYTES = 2 * 1024 * 1024
TOP_LEVEL = {"terraform", "provider", "variable", "resource"}
FORBIDDEN_KEYS = {"provisioner", "connection", "module", "data", "backend", "cloud", "locals", "output", "check", "import"}
EXPR = re.compile(r"(?<!\$)\$\{([^}]*)\}")
REF = re.compile(r"^([a-z_]+)\.([a-z0-9_]+)\.(id|name)$")
VAR = re.compile(r"^var\.(region|project)$")
TIMEOUT_SECONDS = 120


def timeout_seconds() -> float:
    try:
        return max(1.0, min(600.0, float(os.environ.get("ARCHITEKT_TOFU_TIMEOUT", TIMEOUT_SECONDS))))
    except ValueError:
        return float(TIMEOUT_SECONDS)


def run_bounded(cmd: list[str], cwd: str, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """Run a tool in its own process group; on timeout kill the whole group, not just the child."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _walk(value: Any, path: str, problems: list[str], refs: list[tuple[str, str]]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if k in FORBIDDEN_KEYS:
                problems.append(f"{path}.{k}: forbidden block")
            _walk(v, f"{path}.{k}", problems, refs)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _walk(v, f"{path}[{i}]", problems, refs)
    elif isinstance(value, str):
        if "%{" in value.replace("%%{", ""):
            problems.append(f"{path}: template directive")
        for m in EXPR.finditer(value):
            inner = m.group(1)
            if REF.match(inner):
                refs.append((path, inner))
            elif not VAR.match(inner):
                problems.append(f"{path}: expression '${{{inner}}}' is not an allowlisted reference")
            if m.group(0) != value:
                problems.append(f"{path}: an expression must be the whole value")


def check_structure(files: dict[str, bytes]) -> dict:
    problems: list[str] = []
    names = set(files)
    if names != ALLOWED_FILES:
        problems.append(f"bundle must contain exactly {sorted(ALLOWED_FILES)}; found {sorted(names)}")
    for name, data in files.items():
        if len(data) > MAX_FILE_BYTES:
            problems.append(f"{name} is larger than {MAX_FILE_BYTES} bytes")
    try:
        manifest = json.loads(files.get("manifest.json", b"{}"))
    except ValueError:
        return {"status": "STRUCTURE_INVALID", "problems": ["manifest.json is not JSON"]}
    for name, expected in sorted((manifest.get("files") or {}).items()):
        actual = hashlib.sha256(files.get(name, b"")).hexdigest()
        if actual != expected:
            problems.append(f"{name}: hash does not match the manifest")
    try:
        doc = json.loads(files.get("main.tf.json", b"{}"))
    except ValueError:
        return {"status": "STRUCTURE_INVALID", "problems": problems + ["main.tf.json is not JSON"]}
    extra = set(doc) - TOP_LEVEL
    if extra:
        problems.append(f"unexpected top-level blocks {sorted(extra)}")
    declared = set()
    for rtype, items in (doc.get("resource") or {}).items():
        if rtype not in ALLOWED_RESOURCE_TYPES:
            problems.append(f"resource type {rtype} is not allowlisted")
        for rname in items:
            declared.add(f"{rtype}.{rname}")
    providers = set((doc.get("terraform") or {}).get("required_providers", {}))
    if not providers <= {"aws", "azurerm", "google"} or len(providers) != 1:
        problems.append(f"unexpected providers {sorted(providers)}")
    refs: list[tuple[str, str]] = []
    _walk(doc, "$", problems, refs)
    for path, ref in refs:
        target = ".".join(ref.split(".")[:2])
        if target not in declared:
            problems.append(f"{path}: reference to undeclared resource {target}")
    return {
        "status": "STRUCTURE_VALID" if not problems else "STRUCTURE_INVALID",
        "problems": problems,
        "resources": len(declared),
        "references": len(refs),
    }


def read_bundle(data: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            if info.filename not in ALLOWED_FILES or "/" in info.filename or info.is_dir():
                files.setdefault("__rejected__", b"")
                continue
            if info.file_size > MAX_FILE_BYTES:
                raise ValueError(f"{info.filename} is too large")
            files[info.filename] = zf.read(info)
    return files


def run_tofu(files: dict[str, bytes]) -> dict:
    tofu = os.environ.get("ARCHITEKT_TOFU")
    mirror = os.environ.get("ARCHITEKT_PROVIDER_MIRROR")
    if not tofu:
        return {"status": "NOT_RUN", "reason": "ARCHITEKT_TOFU is not set; no OpenTofu binary configured"}
    if not mirror or not os.path.isdir(mirror):
        return {"status": "NOT_RUN", "reason": "ARCHITEKT_PROVIDER_MIRROR is not a directory; Architekt never downloads providers"}
    if not os.path.isfile(tofu) or not os.access(tofu, os.X_OK):
        return {"status": "TOOL_ERROR", "reason": "configured OpenTofu path is not an executable file"}
    with open(tofu, "rb") as fh:
        tool_hash = hashlib.sha256(fh.read()).hexdigest()
    scratch = tempfile.mkdtemp(prefix="architekt-validate-")
    try:
        work = os.path.join(scratch, "module")
        home = os.path.join(scratch, "home")
        os.makedirs(work)
        os.makedirs(home)
        with open(os.path.join(work, "main.tf.json"), "wb") as fh:
            fh.write(files["main.tf.json"])
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1",
               "TF_CLI_CONFIG_FILE": os.devnull}
        try:
            limit = timeout_seconds()
            init = run_bounded([tofu, "init", "-backend=false", "-input=false", f"-plugin-dir={mirror}"], work, env, limit)
            if init.returncode != 0:
                return {"status": "TOOL_ERROR", "reason": "init failed", "tool_sha256": tool_hash,
                        "output": init.stderr.decode("utf-8", "replace")[-2000:].replace(scratch, "<scratch>")}
            val = run_bounded([tofu, "validate", "-json"], work, env, limit)
        except subprocess.TimeoutExpired:
            return {"status": "TOOL_ERROR", "reason": f"timed out after {limit:g}s; the tool's process group was stopped", "tool_sha256": tool_hash}
        try:
            result = json.loads(val.stdout)
        except ValueError:
            return {"status": "TOOL_ERROR", "reason": "validate did not return JSON", "tool_sha256": tool_hash}
        diags = [{"severity": d.get("severity"), "summary": d.get("summary")} for d in result.get("diagnostics", [])][:50]
        return {"status": "SCHEMA_VALID" if result.get("valid") else "SCHEMA_INVALID", "tool_sha256": tool_hash, "diagnostics": diags}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def validate_bundle(data: bytes) -> dict:
    try:
        files = read_bundle(data)
    except (zipfile.BadZipFile, ValueError) as exc:
        return {"structure": {"status": "STRUCTURE_INVALID", "problems": [str(exc)]}, "schema": {"status": "NOT_RUN", "reason": "structure check failed"}}
    structure = check_structure(files)
    if structure["status"] != "STRUCTURE_VALID":
        return {"structure": structure, "schema": {"status": "NOT_RUN", "reason": "structure check failed"}}
    return {
        "structure": structure,
        "schema": run_tofu(files),
        "note": "Neither check proves a cloud account can deploy this module. Architekt never runs plan or apply.",
    }
