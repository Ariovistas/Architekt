"""Durable background jobs.

Jobs live in SQLite, so a restart never loses one. A worker claims a job with a lease, renews the
lease with heartbeats, and publishes its result fenced by the lease owner: if the lease expired and
another worker took over, the stale worker's result is refused (``LeaseLost``). Queued jobs can be
cancelled at once; running jobs see the cancel request at their next checkpoint.

The runner is deliberately small: one thread, cooperative checkpoints, bounded retries for
transient errors and none for input errors.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable

from .errors import ArchitektError, InvalidInput
from .store import LeaseLost

KINDS = ("export", "sweep", "bundle", "validate-artifact")


class Cancelled(Exception):
    pass


class Checkpoint:
    def __init__(self, store, job: dict, owner: str, lease_seconds: float):
        self.store, self.job, self.owner, self.lease = store, job, owner, lease_seconds

    def __call__(self, progress: int, message: str) -> None:
        if self.store.heartbeat(self.job["id"], self.owner, progress, message, self.lease):
            raise Cancelled()


class JobRunner:
    def __init__(self, studio, lease_seconds: float = 60.0, poll_seconds: float = 0.5):
        self.studio = studio
        self.owner = f"worker-{uuid.uuid4().hex[:12]}"
        self.lease = lease_seconds
        self.poll = poll_seconds
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.handlers: dict[str, Callable[[dict, Checkpoint], dict]] = {
            "export": studio._job_export,
            "sweep": studio._job_sweep,
            "bundle": studio._job_bundle,
            "validate-artifact": studio._job_validate_artifact,
        }

    def run_one(self) -> dict | None:
        """Claim and run one job. Returns the finished job, or None if nothing was queued."""
        job = self.studio.store.claim_job(self.owner, self.lease)
        if job is None:
            return None
        cp = Checkpoint(self.studio.store, job, self.owner, self.lease)
        try:
            cp(5, "running")
            result = self.handlers[job["kind"]](job["params"], cp)
            return self.studio.store.finish_job(job["id"], self.owner, "succeeded", result=result)
        except Cancelled:
            return self.studio.store.finish_job(job["id"], self.owner, "cancelled")
        except LeaseLost:
            return None
        except InvalidInput as exc:
            return self._fail(job, "invalid_input", str(exc), retry=False)
        except ArchitektError as exc:
            return self._fail(job, getattr(exc, "code", "error"), str(exc), retry=False)
        except Exception as exc:  # noqa: BLE001 - a job must always end in a recorded state
            return self._fail(job, "internal", f"{type(exc).__name__}: {exc}", retry=True)

    def _fail(self, job: dict, cls: str, msg: str, retry: bool) -> dict | None:
        try:
            return self.studio.store.finish_job(job["id"], self.owner, "failed", error_class=cls,
                                                error_message=msg, retry=retry)
        except LeaseLost:
            return None

    def drain(self, limit: int = 100) -> list[dict]:
        done = []
        for _ in range(limit):
            res = self.run_one()
            if res is None and not self._queued():
                break
            if res is not None:
                done.append(res)
        return done

    def _queued(self) -> bool:
        with self.studio.store.conn() as con:
            return con.execute("SELECT 1 FROM jobs WHERE state='queued' LIMIT 1").fetchone() is not None

    # ---- background thread -------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="architekt-jobs", daemon=True)
        self._thread.start()

    def notify(self) -> None:
        self._wake.set()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                ran = self.run_one()
            except Exception:  # noqa: BLE001 - keep the loop alive; the job row records failures
                ran = None
            if ran is None:
                self._wake.wait(self.poll)
                self._wake.clear()
