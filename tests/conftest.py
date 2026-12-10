from __future__ import annotations

import functools
import http.server
import os
import socketserver
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Point YTDLP_SRC at a yt-dlp checkout to test against that source instead of the installed
# package (handy when the queue and the engine are developed together).
FORK = os.environ.get("YTDLP_SRC") or ""

for entry in (str(ROOT), FORK):
    if entry and entry not in sys.path:
        sys.path.insert(0, entry)

from dlc.config import Config


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args, **kwargs):  # keep pytest output readable
        pass


@pytest.fixture(scope="session")
def media_server(tmp_path_factory):
    """A loopback HTTP server serving one 4 MiB file — the measurement from the plan."""
    directory = tmp_path_factory.mktemp("media")
    (directory / "clip.mp4").write_bytes(b"\x00" + bytes(4 * 1024 * 1024))
    handler = functools.partial(_Quiet, directory=str(directory))

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, *args):  # a broken pipe from a cancelled download is fine
            pass

    httpd = Server(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    yield f"http://127.0.0.1:{port}"
    httpd.shutdown()


@pytest.fixture(scope="session")
def slow_server(tmp_path_factory):
    """A loopback server that trickles bytes, so a cancel can land mid-transfer."""
    directory = tmp_path_factory.mktemp("slow")
    (directory / "slow.mp4").write_bytes(b"\x00" + bytes(2 * 1024 * 1024))

    class Trickle(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args, **kwargs):
            pass

        def copyfile(self, source, outputfile):
            import time

            while True:
                chunk = source.read(32768)
                if not chunk:
                    return
                try:
                    outputfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                time.sleep(0.05)

    handler = functools.partial(Trickle, directory=str(directory))

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, *args):
            pass

    httpd = Server(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
def make_config(tmp_path):
    def factory(**overrides) -> Config:
        values: dict[str, Any] = {
            "state_dir": tmp_path / "state",
            "outdir": tmp_path / "out",
            "outtmpl": str(tmp_path / "out" / "%(title)s.%(ext)s"),
            "max_concurrent": 1,
            "retry_transient": 0,
            "retry_delay": 0,
            "socket_timeout": 10,
            "allow_private": True,
            "auth_user": "user",
            "auth_password": "secret",
        }
        values.update(overrides)
        cfg = Config(**values)
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        cfg.outdir.mkdir(parents=True, exist_ok=True)
        return cfg

    return factory