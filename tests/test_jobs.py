from __future__ import annotations

import pytest

from dlc.jobs import Job, Store


def test_add_and_get_roundtrip(tmp_path):
    store = Store(tmp_path / "jobs.db", writable=True)
    job = store.add("https://example.com/v", {"audio": "mp3"})
    assert job.state == "queued"
    assert job.options == {"audio": "mp3"}
    assert store.get(job.id).url == "https://example.com/v"
    store.close()


def test_update_rejects_unknown_state_and_unknown_fields(tmp_path):
    store = Store(tmp_path / "jobs.db", writable=True)
    job = store.add("https://example.com/v")
    with pytest.raises(ValueError):
        store.update(job.id, state="exploded")
    with pytest.raises(ValueError):
        store.update(job.id, url="https://elsewhere")
    store.close()


def test_read_only_store_refuses_writes(tmp_path):
    path = tmp_path / "jobs.db"
    writer = Store(path, writable=True)
    job = writer.add("https://example.com/v")
    writer.close()
    reader = Store(path, writable=False)
    assert reader.get(job.id) is not None
    with pytest.raises(PermissionError):
        reader.add("https://example.com/other")
    with pytest.raises(PermissionError):
        reader.update(job.id, state="done")
    reader.close()


def test_list_filters_and_limits(tmp_path):
    store = Store(tmp_path / "jobs.db", writable=True)
    first = store.add("https://example.com/1")
    second = store.add("https://example.com/2")
    store.update(second.id, state="done")
    assert [j.id for j in store.list(state="active")] == [first.id]
    assert [j.id for j in store.list(state="done")] == [second.id]
    assert len(store.recent(limit=1)) == 1
    store.close()


def test_recover_fails_interrupted_jobs(tmp_path):
    store = Store(tmp_path / "jobs.db", writable=True)
    job = store.add("https://example.com/v")
    store.update(job.id, state="downloading")
    assert store.recover() == 1
    recovered = store.get(job.id)
    assert recovered.state == "failed"
    assert "restart" in (recovered.error or "")
    store.close()


def test_job_flags():
    job = Job(id="a", url="u", state="done")
    assert job.finished and not job.active
    assert Job(id="b", url="u", state="downloading").active
