"""Durable jobs: idempotent submission, leases, fencing, retries, cancellation and the runner."""
import time

import pytest

from architekt.errors import InvalidInput, NotFound
from architekt.jobs import Cancelled, Checkpoint, JobRunner
from architekt.service import Studio
from architekt.store import LeaseLost


@pytest.fixture
def studio(tmp_path):
    return Studio(tmp_path / "data")


@pytest.fixture
def store(studio):
    return studio.store


def new_job(store, digest="d1", key=None, attempts=3):
    job, created = store.create_job("sweep", digest, {"revision_id": "r"}, key, max_attempts=attempts)
    return job


def test_create_job_is_idempotent_for_same_input(store):
    a, created_a = store.create_job("sweep", "d1", {"x": 1})
    b, created_b = store.create_job("sweep", "d1", {"x": 1})
    assert created_a and not created_b and a["id"] == b["id"]
    assert a["state"] == "queued" and a["attempt"] == 0 and a["result"] is None and "result_json" not in a


def test_idempotency_key_and_kind_separate_jobs(store):
    a, _ = store.create_job("sweep", "d1", {}, "k1")
    b, created = store.create_job("sweep", "d1", {}, "k2")
    c, created_c = store.create_job("bundle", "d1", {}, "k1")
    assert created and created_c and len({a["id"], b["id"], c["id"]}) == 3


@pytest.mark.parametrize("key", ["", "x" * 129, 42])
def test_bad_idempotency_key_rejected(store, key):
    with pytest.raises(InvalidInput):
        store.create_job("sweep", "d1", {}, key)


def test_failed_or_cancelled_job_does_not_block_resubmission(store):
    job = new_job(store)
    store.cancel_job(job["id"])
    again, created = store.create_job("sweep", "d1", {"revision_id": "r"})
    assert created and again["id"] != job["id"]


def test_claim_takes_oldest_and_sets_lease(store):
    first = new_job(store, "a")
    new_job(store, "b")
    claimed = store.claim_job("w1", lease_seconds=30, clock=1000.0)
    assert claimed["id"] == first["id"] and claimed["state"] == "running"
    assert claimed["attempt"] == 1 and claimed["lease_owner"] == "w1" and claimed["lease_until"] == 1030.0


def test_claim_returns_none_when_empty(store):
    assert store.claim_job("w1") is None


def test_expired_lease_is_requeued_then_claimed_by_another_worker(store):
    job = new_job(store)
    store.claim_job("w1", lease_seconds=10, clock=1000.0)
    again = store.claim_job("w2", lease_seconds=10, clock=1011.0)
    assert again["id"] == job["id"] and again["lease_owner"] == "w2" and again["attempt"] == 2


def test_lease_expiry_fails_job_after_max_attempts(store):
    job = new_job(store, attempts=2)
    store.claim_job("w1", 10, clock=1000.0)
    store.claim_job("w2", 10, clock=1011.0)
    assert store.expire_leases(clock=1100.0) == 1
    final = store.get_job(job["id"])
    assert final["state"] == "failed" and final["error_class"] == "interrupted"


def test_stale_worker_cannot_finish_or_heartbeat(store):
    job = new_job(store)
    store.claim_job("w1", 10, clock=1000.0)
    store.claim_job("w2", 10, clock=1011.0)
    with pytest.raises(LeaseLost):
        store.finish_job(job["id"], "w1", "succeeded", result={"x": 1})
    with pytest.raises(LeaseLost):
        store.heartbeat(job["id"], "w1", 50, "still here")
    done = store.finish_job(job["id"], "w2", "succeeded", result={"ok": True})
    assert done["state"] == "succeeded" and done["result"] == {"ok": True} and done["progress"] == 100


def test_heartbeat_clamps_progress_and_reports_cancel(store):
    job = new_job(store)
    store.claim_job("w1")
    assert store.heartbeat(job["id"], "w1", 250, "m" * 500) is False
    j = store.get_job(job["id"])
    assert j["progress"] == 100 and len(j["message"]) == 200
    store.cancel_job(job["id"])
    assert store.get_job(job["id"])["cancel_requested"] is True
    assert store.heartbeat(job["id"], "w1", 10, "x") is True


def test_cancel_queued_job_is_immediate(store):
    job = new_job(store)
    assert store.cancel_job(job["id"])["state"] == "cancelled"
    assert store.claim_job("w1") is None


def test_cancel_unknown_job(store):
    with pytest.raises(NotFound):
        store.cancel_job("nope")


def test_retryable_failure_requeues_until_attempts_run_out(store):
    job = new_job(store, attempts=2)
    store.claim_job("w1")
    j = store.finish_job(job["id"], "w1", "failed", error_class="internal", error_message="boom", retry=True)
    assert j["state"] == "queued" and j["message"] == "retrying"
    store.claim_job("w1")
    j = store.finish_job(job["id"], "w1", "failed", error_class="internal", error_message="boom", retry=True)
    assert j["state"] == "failed" and j["attempt"] == 2


def test_checkpoint_raises_cancelled(store):
    job = new_job(store)
    claimed = store.claim_job("w1")
    cp = Checkpoint(store, claimed, "w1", 60)
    cp(10, "fine")
    store.cancel_job(job["id"])
    with pytest.raises(Cancelled):
        cp(20, "next step")


# ---- runner with real handlers --------------------------------------------------------------
def head(studio, template):
    return studio.create_project(template, template)["head_revision"]


def test_runner_exports_a_clean_template(studio):
    rid = head(studio, "aws-private-network")
    job, _ = studio.submit_job("export", {"revision_id": rid})
    [done] = JobRunner(studio).drain()
    assert done["id"] == job["id"] and done["state"] == "succeeded"
    art = studio.store.get_artifact(done["result"]["artifact_id"])
    assert art["content_sha256"] == done["result"]["sha256"]
    assert done["result"]["validation"]["structure"]["status"] == "STRUCTURE_VALID"
    assert done["result"]["validation"]["schema"]["status"] == "NOT_RUN"


def test_runner_export_of_concept_design_fails_without_retry(studio):
    rid = head(studio, "conceptual-redundant-service")
    studio.submit_job("export", {"revision_id": rid})
    [done] = JobRunner(studio).drain()
    assert done["state"] == "failed" and done["attempt"] == 1
    assert done["error_class"] != "internal"


def test_runner_sweep_and_bundle(studio):
    rid = head(studio, "conceptual-redundant-service")
    studio.submit_job("sweep", {"revision_id": rid})
    studio.submit_job("bundle", {"revision_id": rid})
    done = {j["kind"]: j for j in JobRunner(studio).drain()}
    assert done["sweep"]["result"]["single_points_of_failure"] == 2
    sha = done["bundle"]["result"]["bundle_sha256"]
    from architekt.interchange import verify_bundle
    assert verify_bundle(studio.bundle_bytes(sha))["ok"]


def test_runner_retries_unexpected_errors(studio, monkeypatch):
    rid = head(studio, "conceptual-redundant-service")
    calls = []

    def flaky(params, cp):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("disk hiccup")
        return {"ok": True}

    runner = JobRunner(studio)
    runner.handlers["sweep"] = flaky
    studio.submit_job("sweep", {"revision_id": rid})
    done = runner.drain()
    assert len(calls) == 3 and done[-1]["state"] == "succeeded" and done[-1]["attempt"] == 3


def test_runner_records_cancel_mid_run(studio):
    rid = head(studio, "conceptual-redundant-service")
    job, _ = studio.submit_job("sweep", {"revision_id": rid})
    runner = JobRunner(studio)

    def slow(params, cp):
        studio.store.cancel_job(job["id"])
        cp(50, "half way")
        return {"never": True}

    runner.handlers["sweep"] = slow
    [done] = runner.drain()
    assert done["state"] == "cancelled" and done["result"] is None


def test_submit_rejects_unknown_kind_and_missing_revision(studio):
    with pytest.raises(InvalidInput):
        studio.submit_job("deploy", {})
    with pytest.raises(NotFound):
        studio.submit_job("export", {"revision_id": "missing"})


def test_same_revision_export_deduplicates(studio):
    rid = head(studio, "aws-private-network")
    a, ca = studio.submit_job("export", {"revision_id": rid})
    b, cb = studio.submit_job("export", {"revision_id": rid})
    assert ca and not cb and a["id"] == b["id"]


def test_background_runner_thread_finishes_work(studio):
    rid = head(studio, "conceptual-redundant-service")
    runner = JobRunner(studio, poll_seconds=0.05)
    runner.start()
    try:
        job, _ = studio.submit_job("sweep", {"revision_id": rid})
        runner.notify()
        deadline = time.time() + 10
        while studio.store.get_job(job["id"])["state"] != "succeeded" and time.time() < deadline:
            time.sleep(0.05)
        assert studio.store.get_job(job["id"])["state"] == "succeeded"
    finally:
        runner.stop()
