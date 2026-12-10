from __future__ import annotations

import time

from dlc.jobs import Store
from dlc.worker import Coordinator


def wait_for(store, job_id, timeout=45.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = store.get(job_id)
        if job is not None and job.finished:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_byte_counters_survive_a_postprocessing_event(make_config, media_server):
    """The finished job must still report what it downloaded, not just the final move."""
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    try:
        job = coordinator.submit(f"{media_server}/clip.mp4")
        finished = wait_for(store, job.id)
        assert finished.state == "done"
        progress = finished.progress or {}
        assert progress.get("downloaded_bytes") == 4 * 1024 * 1024 + 1
    finally:
        coordinator.stop()
        store.close()
