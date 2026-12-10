"""`dlc serve`: the daemon — worker pool + web app + a small control socket for the CLI.

One process owns the queue; the CLI is a client. That is the invariant that keeps the
terminal's view and the browser's view identical.
"""

from __future__ import annotations

import json
import os
import socketserver
import threading
from typing import Any

from .config import Config
from .jobs import Store
from .worker import Coordinator


class _ControlHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            line = self.rfile.readline(65536)
            if not line:
                return
            request = json.loads(line.decode() or "{}")
            response = self.server.dispatch(request)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - a bad client must not kill the daemon
            response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        self.wfile.write((json.dumps(response) + "\n").encode())


class ControlServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str, coordinator: Coordinator, store: Store):
        self.coordinator = coordinator
        self.store = store
        super().__init__(path, _ControlHandler)

    def dispatch(self, request: dict[str, Any]) -> dict[str, Any]:
        command = request.get("cmd")
        if command == "ping":
            return {"ok": True, "pong": True, "depth": self.coordinator.depth()}
        if command == "add":
            job = self.coordinator.submit(request.get("url", ""), request.get("options") or {})
            return {"ok": True, "job": job.as_dict()}
        if command == "cancel":
            return {"ok": True, "cancelled": self.coordinator.cancel(request.get("id", ""))}
        return {"ok": False, "error": f"unknown command {command!r}"}


def start_control_socket(cfg: Config, coordinator: Coordinator, store: Store) -> ControlServer:
    path = str(cfg.socket_path)
    if os.path.exists(path):
        os.unlink(path)
    server = ControlServer(path, coordinator, store)
    os.chmod(path, 0o600)
    thread = threading.Thread(target=server.serve_forever, name="dlc-control", daemon=True)
    thread.start()
    return server


def serve(cfg: Config) -> None:
    import uvicorn

    from .web import build_app

    cfg.require_auth()
    store = Store(cfg.db_path, writable=True)
    store.recover()  # jobs mid-flight at the last shutdown are marked failed, not resumed
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    control = start_control_socket(cfg, coordinator, store)
    app = build_app(cfg, store, coordinator)
    try:
        uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info", access_log=True)
    finally:
        control.shutdown()
        coordinator.stop()
        store.close()
