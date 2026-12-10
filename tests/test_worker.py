from __future__ import annotations

import os
import time

from dlc.jobs import Store
from dlc.worker import Coordinator, is_transient


def wait_for(store, job_id, timeout=45.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = store.get(job_id)
        if job is not None and job.finished:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish; last state {store.get(job_id)}")


def test_transient_matcher():
    assert is_transient("ERROR: unable to download video data: HTTP Error 403: Forbidden")
    assert is_transient("Read timed out.")
    assert not is_transient("ERROR: Video unavailable")


def test_download_reaches_done_with_progress(make_config, media_server):
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    try:
        job = coordinator.submit(f"{media_server}/clip.mp4")
        finished = wait_for(store, job.id)
        assert finished.state == "done", finished.error
        assert finished.progress, "no progress was recorded"
        assert finished.outfile and os.path.exists(finished.outfile)
    finally:
        coordinator.stop()
        store.close()


def test_cancel_of_a_queued_job(make_config, media_server):
    cfg = make_config(max_concurrent=1)
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    try:
        first = coordinator.submit(f"{media_server}/clip.mp4")
        second = coordinator.submit(f"{media_server}/clip.mp4?again=1")
        assert coordinator.cancel(second.id) is True
        assert wait_for(store, second.id).state == "cancelled"
        assert wait_for(store, first.id).state == "done"
    finally:
        coordinator.stop()
        store.close()


def test_cancel_mid_transfer(make_config, slow_server):
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    try:
        job = coordinator.submit(f"{slow_server}/slow.mp4")
        deadline = time.time() + 15
        while time.time() < deadline:
            current = store.get(job.id)
            if current.state == "downloading" and (current.progress or {}).get("downloaded_bytes"):
                break
            time.sleep(0.05)
        assert coordinator.cancel(job.id) is True
        finished = wait_for(store, job.id)
        assert finished.state == "cancelled"
        leftover = [p for p in os.listdir(cfg.outdir) if p.endswith(".part")]
        assert leftover, "a cancelled transfer is expected to leave its .part behind"
    finally:
        coordinator.stop()
        store.close()


def test_failure_is_recorded(make_config, media_server):
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    try:
        job = coordinator.submit(f"{media_server}/missing.mp4")
        finished = wait_for(store, job.id)
        assert finished.state == "failed"
        assert finished.error
    finally:
        coordinator.stop()
        store.close()


def test_slot_is_released_after_a_failure(make_config, media_server):
    """The old wrapper could leak a slot permanently; two failures must still allow a third job."""
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    try:
        for _ in range(2):
            bad = coordinator.submit(f"{media_server}/missing.mp4")
            assert wait_for(store, bad.id).state == "failed"
        good = coordinator.submit(f"{media_server}/clip.mp4")
        assert wait_for(store, good.id).state == "done"
    finally:
        coordinator.stop()
        store.close()
