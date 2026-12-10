from __future__ import annotations

import time

from dlc import cli
from dlc.jobs import Store
from dlc.server import start_control_socket
from dlc.worker import Coordinator


def wait_terminal(store, job_id, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = store.get(job_id)
        if job is not None and job.finished:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_control_socket_queues_and_watch_sees_it(make_config, media_server, monkeypatch):
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    server = start_control_socket(cfg, coordinator, store)
    monkeypatch.setenv("DLC_STATE_DIR", str(cfg.state_dir))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(cfg.outdir))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(cfg.outdir))
    try:
        reply = cli.rpc(cfg, {"cmd": "add", "url": f"{media_server}/clip.mp4"})
        job_id = reply["job"]["id"]
        assert reply["job"]["state"] == "queued"
        assert cli.main(["watch", job_id, "--interval", "0.1"]) == 0
        assert store.get(job_id).state == "done"
    finally:
        server.shutdown()
        coordinator.stop()
        store.close()


def test_cli_ls_reads_the_store_without_a_daemon(make_config, monkeypatch, capsys):
    cfg = make_config()
    writer = Store(cfg.db_path, writable=True)
    job = writer.add("https://example.com/v")
    writer.update(job.id, state="done", outfile="/out/v.mp4")
    writer.close()
    monkeypatch.setenv("DLC_STATE_DIR", str(cfg.state_dir))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(cfg.outdir))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(cfg.outdir))
    assert cli.main(["ls"]) == 0
    printed = capsys.readouterr().out
    assert job.id in printed and "done" in printed
    assert cli.main(["status", job.id, "--json"]) == 0


def test_cli_add_without_daemon_explains_itself(make_config, monkeypatch, capsys):
    cfg = make_config()
    monkeypatch.setenv("DLC_STATE_DIR", str(cfg.state_dir))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(cfg.outdir))
    assert cli.main(["add", "https://example.com/v"]) == 2
    assert "dlc serve" in capsys.readouterr().err


def test_cli_rejects_an_unknown_job(make_config, monkeypatch, capsys):
    cfg = make_config()
    writer = Store(cfg.db_path, writable=True)
    writer.close()
    monkeypatch.setenv("DLC_STATE_DIR", str(cfg.state_dir))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(cfg.outdir))
    assert cli.main(["status", "nope"]) == 2
    assert "no such job" in capsys.readouterr().err

def test_config_does_not_create_the_output_dir(make_config, monkeypatch, tmp_path):
    """A CLI on a box without the output path must still answer `ls`."""
    missing = tmp_path / "nope" / "out"
    monkeypatch.setenv("DLC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("DLC_OUTPUT_DIR", str(missing))
    from dlc.config import Config

    cfg = Config.from_env()
    assert cfg.state_dir.is_dir()
    assert not missing.exists()
