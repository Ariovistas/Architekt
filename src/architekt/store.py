"""SQLite project store.

* Revisions are immutable. Saving writes the revision and moves the project head in one
  transaction, and only if the caller's expected head still matches (optimistic concurrency).
* Analyses attach to a fixed revision, never to a draft.
* Artifacts are written to a staging file, fsynced and renamed into place before the database row
  that points at them is committed; startup removes abandoned staging files.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .canonical import canonical_dumps, digest
from .errors import Conflict, InvalidInput, NotFound

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  head_revision TEXT,
  archived_at TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  parent_id TEXT REFERENCES revisions(id),
  seq INTEGER NOT NULL,
  message TEXT NOT NULL,
  graph_json TEXT NOT NULL,
  layout_json TEXT NOT NULL,
  semantic_hash TEXT NOT NULL,
  layout_hash TEXT NOT NULL,
  catalog_digest TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (project_id, seq)
);
CREATE TABLE IF NOT EXISTS analyses (
  id TEXT PRIMARY KEY,
  revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  input_digest TEXT NOT NULL,
  engine_digest TEXT NOT NULL,
  status TEXT NOT NULL,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY,
  revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
  analysis_id TEXT NOT NULL REFERENCES analyses(id),
  kind TEXT NOT NULL,
  content_sha256 TEXT NOT NULL,
  byte_count INTEGER NOT NULL,
  media_type TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  validation_json TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalogs (
  digest TEXT PRIMARY KEY,
  body_json TEXT NOT NULL,
  versions_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  input_digest TEXT NOT NULL,
  idempotency_key TEXT,
  params_json TEXT NOT NULL,
  state TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 3,
  lease_owner TEXT,
  lease_until REAL,
  progress INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT '',
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  error_class TEXT,
  error_message TEXT,
  result_json TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_by_state ON jobs (state, created_at);
CREATE INDEX IF NOT EXISTS jobs_by_input ON jobs (kind, input_digest);
CREATE TABLE IF NOT EXISTS review_notes (
  id TEXT PRIMARY KEY,
  revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
  node_id TEXT,
  note TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""
SCHEMA_VERSION = "2"
JOB_STATES = ("queued", "running", "succeeded", "failed", "cancelled")
TERMINAL = ("succeeded", "failed", "cancelled")


class LeaseLost(Exception):
    """The job's lease moved to another worker; this worker must stop without publishing."""


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Store:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.artifact_dir = self.data_dir / "artifacts"
        self.staging_dir = self.data_dir / "staging"
        self.artifact_dir.mkdir(exist_ok=True)
        self.staging_dir.mkdir(exist_ok=True)
        self.db_path = self.data_dir / "architekt.sqlite3"
        self._init()
        self.recover()

    @contextmanager
    def conn(self):
        con = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def tx(self):
        with self.conn() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            else:
                con.execute("COMMIT")

    def _init(self) -> None:
        with self.conn() as con:
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(SCHEMA)
            row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is not None and row["value"] == "1":
            self.migration_backup = self._migrate_from_1()
            return
        with self.conn() as con:
            if row is None:
                con.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            elif row["value"] != SCHEMA_VERSION:
                raise InvalidInput(f"store schema {row['value']} is not supported by this version")

    migration_backup: str | None = None

    def _migrate_from_1(self) -> str:
        """Schema 1 -> 2 adds the catalogs and jobs tables. A backup copy is taken first, always."""
        backups = self.data_dir / "migration-backups"
        backups.mkdir(exist_ok=True)
        dest = backups / f"architekt-schema1-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.sqlite3"
        target = sqlite3.connect(dest)
        with self.conn() as con:
            con.backup(target)
        target.close()
        with self.tx() as con:
            con.execute("UPDATE meta SET value=? WHERE key='schema_version'", (SCHEMA_VERSION,))
        return str(dest)

    def recover(self) -> dict:
        """Remove abandoned staging files and report artifacts whose file is missing or corrupt."""
        removed = 0
        for p in self.staging_dir.iterdir():
            p.unlink(missing_ok=True)
            removed += 1
        broken = []
        with self.conn() as con:
            for row in con.execute("SELECT id, content_sha256 FROM artifacts"):
                path = self.artifact_dir / f"{row['content_sha256']}.zip"
                if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != row["content_sha256"]:
                    broken.append(row["id"])
        return {"staging_removed": removed, "broken_artifacts": broken}

    # ---- projects ---------------------------------------------------------
    def create_project(self, title: str, graph_doc: dict, layout: dict, semantic_hash: str, layout_hash: str,
                       catalog_digest: str, message: str = "Created") -> dict:
        title = _title(title)
        pid, rid = str(uuid.uuid4()), str(uuid.uuid4())
        with self.tx() as con:
            con.execute("INSERT INTO projects (id, title, head_revision, created_at) VALUES (?,?,NULL,?)", (pid, title, now()))
            self._insert_revision(con, rid, pid, None, 1, message, graph_doc, layout, semantic_hash, layout_hash, catalog_digest)
            con.execute("UPDATE projects SET head_revision=? WHERE id=?", (rid, pid))
        return self.get_project(pid)

    def list_projects(self, include_archived: bool = False) -> list[dict]:
        with self.conn() as con:
            q = "SELECT * FROM projects" + ("" if include_archived else " WHERE archived_at IS NULL") + " ORDER BY created_at"
            return [dict(r) for r in con.execute(q)]

    def get_project(self, pid: str) -> dict:
        with self.conn() as con:
            row = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        if row is None:
            raise NotFound("project not found")
        return dict(row)

    def rename_project(self, pid: str, title: str) -> dict:
        with self.tx() as con:
            cur = con.execute("UPDATE projects SET title=? WHERE id=?", (_title(title), pid))
            if cur.rowcount == 0:
                raise NotFound("project not found")
        return self.get_project(pid)

    def archive_project(self, pid: str, archived: bool = True) -> dict:
        with self.tx() as con:
            cur = con.execute("UPDATE projects SET archived_at=? WHERE id=?", (now() if archived else None, pid))
            if cur.rowcount == 0:
                raise NotFound("project not found")
        return self.get_project(pid)

    def delete_project(self, pid: str, confirm_title: str) -> None:
        project = self.get_project(pid)
        if confirm_title != project["title"]:
            raise Conflict("type the project title exactly to confirm deletion", code="confirmation_required")
        with self.tx() as con:
            hashes = [r["content_sha256"] for r in con.execute(
                "SELECT a.content_sha256 FROM artifacts a JOIN revisions r ON a.revision_id=r.id WHERE r.project_id=?", (pid,))]
            con.execute("DELETE FROM projects WHERE id=?", (pid,))
        with self.conn() as con:
            for h in hashes:
                still = con.execute("SELECT 1 FROM artifacts WHERE content_sha256=?", (h,)).fetchone()
                if not still:
                    (self.artifact_dir / f"{h}.zip").unlink(missing_ok=True)

    # ---- revisions --------------------------------------------------------
    def _insert_revision(self, con, rid, pid, parent, seq, message, graph_doc, layout, sh, lh, cd) -> None:
        con.execute(
            "INSERT INTO revisions (id, project_id, parent_id, seq, message, graph_json, layout_json, semantic_hash,"
            " layout_hash, catalog_digest, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (rid, pid, parent, seq, _message(message), canonical_dumps(graph_doc), canonical_dumps(layout), sh, lh, cd, now()),
        )

    def save_revision(self, pid: str, expected_head: str, graph_doc: dict, layout: dict, semantic_hash: str,
                      layout_hash: str, catalog_digest: str, message: str) -> dict:
        rid = str(uuid.uuid4())
        with self.tx() as con:
            row = con.execute("SELECT head_revision, archived_at FROM projects WHERE id=?", (pid,)).fetchone()
            if row is None:
                raise NotFound("project not found")
            if row["archived_at"]:
                raise Conflict("project is archived; restore it before editing", code="archived")
            if row["head_revision"] != expected_head:
                raise Conflict("this project changed since you opened it; reload to see the newer revision",
                               code="revision_conflict")
            seq = con.execute("SELECT MAX(seq) FROM revisions WHERE project_id=?", (pid,)).fetchone()[0] + 1
            self._insert_revision(con, rid, pid, expected_head, seq, message, graph_doc, layout, semantic_hash, layout_hash, catalog_digest)
            con.execute("UPDATE projects SET head_revision=? WHERE id=?", (rid, pid))
        return self.get_revision(rid)

    def get_revision(self, rid: str) -> dict:
        with self.conn() as con:
            row = con.execute("SELECT * FROM revisions WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise NotFound("revision not found")
        out = dict(row)
        out["graph"] = json.loads(out.pop("graph_json"))
        out["layout"] = json.loads(out.pop("layout_json"))
        return out

    def list_revisions(self, pid: str) -> list[dict]:
        self.get_project(pid)
        with self.conn() as con:
            rows = con.execute(
                "SELECT id, parent_id, seq, message, semantic_hash, layout_hash, created_at FROM revisions"
                " WHERE project_id=? ORDER BY seq DESC", (pid,))
            return [dict(r) for r in rows]

    # ---- analyses ---------------------------------------------------------
    def add_analysis(self, rid: str, kind: str, input_digest: str, engine_digest: str, status: str, result: dict) -> dict:
        aid = str(uuid.uuid4())
        self.get_revision(rid)
        with self.tx() as con:
            con.execute(
                "INSERT INTO analyses (id, revision_id, kind, input_digest, engine_digest, status, result_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?)", (aid, rid, kind, input_digest, engine_digest, status, canonical_dumps(result), now()))
        return self.get_analysis(aid)

    def get_analysis(self, aid: str) -> dict:
        with self.conn() as con:
            row = con.execute("SELECT * FROM analyses WHERE id=?", (aid,)).fetchone()
        if row is None:
            raise NotFound("analysis not found")
        out = dict(row)
        out["result"] = json.loads(out.pop("result_json"))
        return out

    def find_analysis(self, rid: str, kind: str, input_digest: str, engine_digest: str) -> dict | None:
        """Idempotency: the same inputs on the same revision return the stored analysis."""
        with self.conn() as con:
            row = con.execute(
                "SELECT id FROM analyses WHERE revision_id=? AND kind=? AND input_digest=? AND engine_digest=?"
                " ORDER BY created_at LIMIT 1", (rid, kind, input_digest, engine_digest)).fetchone()
        return self.get_analysis(row["id"]) if row else None

    # ---- artifacts --------------------------------------------------------
    def add_artifact(self, rid: str, aid: str, kind: str, data: bytes, manifest: dict) -> dict:
        sha = hashlib.sha256(data).hexdigest()
        final = self.artifact_dir / f"{sha}.zip"
        if not final.exists():
            staging = self.staging_dir / f"{uuid.uuid4()}.part"
            with open(staging, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(staging, final)
        art_id = str(uuid.uuid4())
        with self.tx() as con:
            con.execute(
                "INSERT INTO artifacts (id, revision_id, analysis_id, kind, content_sha256, byte_count, media_type,"
                " manifest_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (art_id, rid, aid, kind, sha, len(data), "application/zip", canonical_dumps(manifest), now()))
        return self.get_artifact(art_id)

    def get_artifact(self, art_id: str) -> dict:
        with self.conn() as con:
            row = con.execute("SELECT * FROM artifacts WHERE id=?", (art_id,)).fetchone()
        if row is None:
            raise NotFound("artifact not found")
        out = dict(row)
        out["manifest"] = json.loads(out.pop("manifest_json"))
        out["validation"] = json.loads(out.pop("validation_json")) if out.get("validation_json") else None
        return out

    def artifact_bytes(self, art_id: str) -> bytes:
        art = self.get_artifact(art_id)
        data = (self.artifact_dir / f"{art['content_sha256']}.zip").read_bytes()
        if hashlib.sha256(data).hexdigest() != art["content_sha256"]:
            raise Conflict("artifact file does not match its recorded hash", code="artifact_corrupt")
        return data

    def set_artifact_validation(self, art_id: str, result: dict) -> dict:
        with self.tx() as con:
            con.execute("UPDATE artifacts SET validation_json=? WHERE id=?", (canonical_dumps(result), art_id))
        return self.get_artifact(art_id)

    # ---- review notes -----------------------------------------------------
    def add_note(self, rid: str, note: str, node_id: str | None) -> dict:
        self.get_revision(rid)
        if not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise InvalidInput("note must be 1-2000 characters", path="$.note")
        nid = str(uuid.uuid4())
        with self.tx() as con:
            con.execute("INSERT INTO review_notes (id, revision_id, node_id, note, created_at) VALUES (?,?,?,?,?)",
                        (nid, rid, node_id, note, now()))
        return {"id": nid, "revision_id": rid, "node_id": node_id, "note": note}

    def list_notes(self, rid: str) -> list[dict]:
        with self.conn() as con:
            return [dict(r) for r in con.execute("SELECT * FROM review_notes WHERE revision_id=? ORDER BY created_at", (rid,))]

    # ---- pinned catalogs -------------------------------------------------------
    def put_catalog(self, digest_: str, body: dict, versions: dict) -> None:
        with self.tx() as con:
            con.execute("INSERT OR IGNORE INTO catalogs (digest, body_json, versions_json, created_at) VALUES (?,?,?,?)",
                        (digest_, canonical_dumps(body), canonical_dumps(versions), now()))

    def get_catalog_body(self, digest_: str) -> dict | None:
        with self.conn() as con:
            row = con.execute("SELECT body_json FROM catalogs WHERE digest=?", (digest_,)).fetchone()
        return json.loads(row["body_json"]) if row else None

    def list_catalogs(self) -> list[dict]:
        with self.conn() as con:
            rows = con.execute("SELECT c.digest, c.versions_json, c.created_at,"
                               " (SELECT COUNT(*) FROM revisions r WHERE r.catalog_digest=c.digest) AS revisions"
                               " FROM catalogs c ORDER BY c.created_at")
            return [{"digest": r["digest"], "versions": json.loads(r["versions_json"]), "created_at": r["created_at"],
                     "revisions": r["revisions"]} for r in rows]

    # ---- jobs ---------------------------------------------------------------
    def create_job(self, kind: str, input_digest: str, params: dict, idempotency_key: str | None = None,
                   max_attempts: int = 3) -> tuple[dict, bool]:
        """Create a queued job, or return the existing live or finished job for the same input.

        A failed or cancelled job does not block a new submission.
        """
        if idempotency_key is not None and (not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 128):
            raise InvalidInput("idempotency key must be 1-128 characters", path="Idempotency-Key")
        with self.tx() as con:
            row = con.execute(
                "SELECT id FROM jobs WHERE kind=? AND input_digest=? AND COALESCE(idempotency_key,'')=COALESCE(?,'')"
                " AND state IN ('queued','running','succeeded') ORDER BY created_at DESC LIMIT 1",
                (kind, input_digest, idempotency_key)).fetchone()
            if row:
                existing = row["id"]
            else:
                existing = None
                jid = str(uuid.uuid4())
                ts = now()
                con.execute(
                    "INSERT INTO jobs (id, kind, input_digest, idempotency_key, params_json, state, max_attempts,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,'queued',?,?,?)",
                    (jid, kind, input_digest, idempotency_key, canonical_dumps(params), max_attempts, ts, ts))
        if existing:
            return self.get_job(existing), False
        return self.get_job(jid), True

    def get_job(self, jid: str) -> dict:
        with self.conn() as con:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if row is None:
            raise NotFound("job not found")
        return _job(row)

    def list_jobs(self, limit: int = 50) -> list[dict]:
        with self.conn() as con:
            return [_job(r) for r in con.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (min(limit, 500),))]

    def claim_job(self, owner: str, lease_seconds: float = 60.0, clock: float | None = None) -> dict | None:
        """Take the oldest queued job, or a running job whose lease expired (its worker died)."""
        t = time.time() if clock is None else clock
        with self.tx() as con:
            self._expire_leases(con, t)
            row = con.execute("SELECT id FROM jobs WHERE state='queued' ORDER BY created_at LIMIT 1").fetchone()
            if row is None:
                return None
            con.execute("UPDATE jobs SET state='running', attempt=attempt+1, lease_owner=?, lease_until=?, progress=0,"
                        " message='started', updated_at=? WHERE id=?", (owner, t + lease_seconds, now(), row["id"]))
        return self.get_job(row["id"])

    def _expire_leases(self, con, t: float) -> int:
        n = 0
        for r in con.execute("SELECT id, attempt, max_attempts FROM jobs WHERE state='running' AND lease_until < ?",
                             (t,)).fetchall():
            n += 1
            if r["attempt"] < r["max_attempts"]:
                con.execute("UPDATE jobs SET state='queued', lease_owner=NULL, lease_until=NULL,"
                            " message='requeued after the worker stopped', updated_at=? WHERE id=?", (now(), r["id"]))
            else:
                con.execute("UPDATE jobs SET state='failed', lease_owner=NULL, lease_until=NULL, error_class='interrupted',"
                            " error_message='the worker stopped on every attempt', updated_at=? WHERE id=?", (now(), r["id"]))
        return n

    def expire_leases(self, clock: float | None = None) -> int:
        with self.tx() as con:
            return self._expire_leases(con, time.time() if clock is None else clock)

    def _owned(self, con, jid: str, owner: str) -> sqlite3.Row:
        row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if row is None or row["state"] != "running" or row["lease_owner"] != owner:
            raise LeaseLost(jid)
        return row

    def heartbeat(self, jid: str, owner: str, progress: int, message: str, lease_seconds: float = 60.0) -> bool:
        """Extend the lease and record progress. Returns True if cancellation was requested."""
        with self.tx() as con:
            row = self._owned(con, jid, owner)
            con.execute("UPDATE jobs SET progress=?, message=?, lease_until=?, updated_at=? WHERE id=?",
                        (max(0, min(100, int(progress))), message[:200], time.time() + lease_seconds, now(), jid))
            return bool(row["cancel_requested"])

    def finish_job(self, jid: str, owner: str, state: str, result: dict | None = None, error_class: str | None = None,
                   error_message: str | None = None, retry: bool = False) -> dict:
        """Publish a terminal state, fenced by the lease owner. A stale worker cannot overwrite it."""
        assert state in TERMINAL
        with self.tx() as con:
            row = self._owned(con, jid, owner)
            if state == "failed" and retry and row["attempt"] < row["max_attempts"]:
                con.execute("UPDATE jobs SET state='queued', lease_owner=NULL, lease_until=NULL, error_class=?,"
                            " error_message=?, message='retrying', updated_at=? WHERE id=?",
                            (error_class, (error_message or "")[:500], now(), jid))
            else:
                con.execute("UPDATE jobs SET state=?, lease_owner=NULL, lease_until=NULL, progress=?, result_json=?,"
                            " error_class=?, error_message=?, message=?, updated_at=? WHERE id=?",
                            (state, 100 if state == "succeeded" else row["progress"],
                             canonical_dumps(result) if result is not None else None, error_class,
                             (error_message or "")[:500] or None, state, now(), jid))
        return self.get_job(jid)

    def cancel_job(self, jid: str) -> dict:
        with self.tx() as con:
            row = con.execute("SELECT state FROM jobs WHERE id=?", (jid,)).fetchone()
            if row is None:
                raise NotFound("job not found")
            if row["state"] == "queued":
                con.execute("UPDATE jobs SET state='cancelled', message='cancelled before it started', updated_at=?"
                            " WHERE id=?", (now(), jid))
            elif row["state"] == "running":
                con.execute("UPDATE jobs SET cancel_requested=1, message='cancel requested', updated_at=? WHERE id=?",
                            (now(), jid))
        return self.get_job(jid)

    # ---- health -------------------------------------------------------------
    def health(self) -> dict:
        with self.conn() as con:
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608 (fixed names)
                      for t in ("projects", "revisions", "analyses", "artifacts", "jobs", "review_notes")}
            jobs = {r["state"]: r["n"] for r in con.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state")}
        usage = shutil.disk_usage(self.data_dir)
        return {
            "schema_version": SCHEMA_VERSION,
            "integrity": integrity,
            "counts": counts,
            "jobs": jobs,
            "disk_free_mb": usage.free // (1024 * 1024),
            "database_bytes": self.db_path.stat().st_size,
        }

    # ---- backup -----------------------------------------------------------
    def backup(self, dest_dir: str | Path) -> dict:
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=False)
        target = sqlite3.connect(dest / "architekt.sqlite3")
        with self.conn() as con:
            con.backup(target)
        target.close()
        (dest / "artifacts").mkdir()
        for p in self.artifact_dir.glob("*.zip"):
            (dest / "artifacts" / p.name).write_bytes(p.read_bytes())
        with self.conn() as con:
            revs = {r["id"]: r["semantic_hash"] for r in con.execute("SELECT id, semantic_hash FROM revisions")}
        manifest = {
            "created_at": now(),
            "database_sha256": hashlib.sha256((dest / "architekt.sqlite3").read_bytes()).hexdigest(),
            "revisions": dict(sorted(revs.items())),
            "artifacts": sorted(p.name for p in (dest / "artifacts").glob("*.zip")),
        }
        manifest["digest"] = digest(manifest)
        (dest / "backup-manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
        return manifest


def verify_backup(backup_dir: str | Path) -> dict:
    """Check a backup's database hash and that each stored graph still hashes to its recorded value."""
    from .catalog import load_catalog
    from .graph import parse_graph

    backup_dir = Path(backup_dir)
    manifest = json.loads((backup_dir / "backup-manifest.json").read_text())
    problems = []
    if hashlib.sha256((backup_dir / "architekt.sqlite3").read_bytes()).hexdigest() != manifest["database_sha256"]:
        problems.append("database file hash differs from the manifest")
    catalog = load_catalog()
    try:
        con = sqlite3.connect(backup_dir / "architekt.sqlite3")
        con.row_factory = sqlite3.Row
        try:
            for row in con.execute("SELECT id, graph_json, semantic_hash FROM revisions"):
                try:
                    g = parse_graph(json.loads(row["graph_json"]), catalog)
                    ok = g.semantic_hash() == row["semantic_hash"]
                except Exception:  # unreadable graph is a failed check, never a crash
                    ok = False
                if not ok or manifest["revisions"].get(row["id"]) != row["semantic_hash"]:
                    problems.append(f"revision {row['id']} hash mismatch")
        finally:
            con.close()
    except sqlite3.DatabaseError as exc:
        problems.append(f"database could not be read: {exc}")
    for name in manifest["artifacts"]:
        path = backup_dir / "artifacts" / name
        if not path.is_file():
            problems.append(f"artifact {name} is missing")
        elif hashlib.sha256(path.read_bytes()).hexdigest() + ".zip" != name:
            problems.append(f"artifact {name} hash mismatch")
    return {"ok": not problems, "problems": problems, "revisions": len(manifest["revisions"])}


def _title(title) -> str:
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise InvalidInput("title must be 1-120 characters", path="$.title")
    return title.strip()


def _message(msg) -> str:
    if not isinstance(msg, str) or len(msg) > 500:
        raise InvalidInput("message must be at most 500 characters", path="$.message")
    return msg.strip() or "Saved"


def _job(row) -> dict:
    out = dict(row)
    out["params"] = json.loads(out.pop("params_json"))
    raw = out.pop("result_json")
    out["result"] = json.loads(raw) if raw else None
    out["cancel_requested"] = bool(out["cancel_requested"])
    return out


def restore_backup(backup_dir: str | Path, target_dir: str | Path) -> dict:
    """Restore a verified backup into a new, empty data directory (never over a live one)."""
    target = Path(target_dir)
    if target.exists() and any(target.iterdir()):
        raise Conflict("restore into a new, empty directory; then point Architekt at it", code="target_not_empty")
    check = verify_backup(backup_dir)
    if not check["ok"]:
        raise Conflict("backup failed verification: " + "; ".join(check["problems"][:5]), code="backup_invalid")
    target.mkdir(parents=True, exist_ok=True)
    src = Path(backup_dir)
    shutil.copyfile(src / "architekt.sqlite3", target / "architekt.sqlite3")
    (target / "artifacts").mkdir(exist_ok=True)
    for p in (src / "artifacts").glob("*.zip"):
        shutil.copyfile(p, target / "artifacts" / p.name)
    store = Store(target)
    with store.conn() as con:
        revs = {r["id"]: r["semantic_hash"] for r in con.execute("SELECT id, semantic_hash FROM revisions")}
    manifest = json.loads((src / "backup-manifest.json").read_text())
    if revs != manifest["revisions"]:
        raise Conflict("restored revisions do not match the backup manifest", code="restore_mismatch")
    return {"ok": True, "revisions": len(revs), "artifacts": len(manifest["artifacts"]), "data_dir": str(target)}
