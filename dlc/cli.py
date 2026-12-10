"""`dlc` — talk to the daemon, or read its store.

Commands that change the queue go over the control socket (the daemon is the only
writer). Reads open the SQLite file read-only, so `dlc ls` and `dlc watch` work even
while the daemon is busy.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from typing import Any

from . import __version__
from . import status as statusmod
from .config import Config, ConfigError
from .jobs import TERMINAL_STATES, Store


class DaemonUnavailable(RuntimeError):
    pass


def rpc(cfg: Config, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    if not cfg.socket_path.exists():
        raise DaemonUnavailable(
            f"no daemon at {cfg.socket_path}; start it with `dlc serve` "
            "(or `docker exec dlc dlc serve` inside the container)"
        )
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(cfg.socket_path))
        client.sendall((json.dumps(payload) + "\n").encode())
        chunks = b""
        while not chunks.endswith(b"\n"):
            chunk = client.recv(65536)
            if not chunk:
                break
            chunks += chunk
    finally:
        client.close()
    if not chunks.strip():
        raise DaemonUnavailable("the daemon closed the connection without answering")
    reply = json.loads(chunks.decode())
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error") or "the daemon refused the request")
    return reply


def _store(cfg: Config) -> Store:
    if not cfg.db_path.exists():
        raise DaemonUnavailable(f"no job store at {cfg.db_path}; has the daemon ever run?")
    return Store(cfg.db_path, writable=False)


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(payload)


def cmd_add(args: argparse.Namespace, cfg: Config) -> int:
    options: dict[str, Any] = {}
    if args.audio:
        options["audio"] = args.audio
    if args.no_playlist:
        options["playlist"] = False
    reply = rpc(cfg, {"cmd": "add", "url": args.url, "options": options})
    job = reply["job"]
    if args.json:
        print(json.dumps({"id": job["id"], "state": job["state"], "url": job["url"]}))
    else:
        print(f"{job['id']}  queued")
    return 0


def cmd_ls(args: argparse.Namespace, cfg: Config) -> int:
    store = _store(cfg)
    jobs = store.list(state=args.state, limit=args.limit)
    if args.json:
        print(json.dumps([statusmod.to_json(job) for job in jobs], indent=2))
        return 0
    if not jobs:
        print("no jobs")
        return 0
    for job in jobs:
        print(statusmod.render_line(job))
    return 0


def cmd_status(args: argparse.Namespace, cfg: Config) -> int:
    job = _store(cfg).get(args.id)
    if job is None:
        print(f"no such job: {args.id}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(statusmod.to_json(job), indent=2))
    else:
        print(statusmod.render_line(job))
    return 0 if job.state != "failed" else 1


def cmd_watch(args: argparse.Namespace, cfg: Config) -> int:
    store = _store(cfg)
    seen: dict[str, str] = {}
    exit_code = 0
    while True:
        pending = False
        for job_id in args.ids:
            job = store.get(job_id)
            if job is None:
                if job_id not in seen:
                    print(f"{job_id}  missing", file=sys.stderr)
                    seen[job_id] = "missing"
                exit_code = 2
                continue
            line = statusmod.render_line(job)
            if seen.get(job_id) != line:
                if args.json_lines:
                    print(json.dumps(statusmod.to_json(job)), flush=True)
                else:
                    print(line, flush=True)
                seen[job_id] = line
            if job.state not in TERMINAL_STATES:
                pending = True
            elif job.state == "failed":
                exit_code = 1
        if not pending:
            return exit_code
        time.sleep(args.interval)


def cmd_cancel(args: argparse.Namespace, cfg: Config) -> int:
    for job_id in args.ids:
        reply = rpc(cfg, {"cmd": "cancel", "id": job_id})
        print(f"{job_id}  {'cancelling' if reply.get('cancelled') else 'not cancellable'}")
    return 0


def cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    from .server import serve

    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    print(f"dlc: serving on http://{cfg.host}:{cfg.port} (state {cfg.state_dir})")
    serve(cfg)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dlc", description="Download queue over yt-dlp")
    parser.add_argument("--version", action="version", version=f"dlc {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="queue a url")
    add.add_argument("url")
    add.add_argument("--audio", metavar="FMT", help="extract audio as mp3/flac/m4a/...")
    add.add_argument("--no-playlist", action="store_true", help="download only the single video")
    add.add_argument("--json", action="store_true")
    add.set_defaults(func=cmd_add)

    ls = sub.add_parser("ls", help="list jobs")
    ls.add_argument("--state", choices=["active", "queued", "downloading", "postprocessing", "done", "failed", "cancelled"])
    ls.add_argument("--limit", type=int, default=20)
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_ls)

    st = sub.add_parser("status", help="one job")
    st.add_argument("id")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    watch = sub.add_parser("watch", help="follow job ids until they finish")
    watch.add_argument("ids", nargs="+")
    watch.add_argument("--interval", type=float, default=0.5)
    watch.add_argument("--json-lines", action="store_true")
    watch.set_defaults(func=cmd_watch)

    cancel = sub.add_parser("cancel", help="cancel jobs")
    cancel.add_argument("ids", nargs="+")
    cancel.set_defaults(func=cmd_cancel)

    serve_p = sub.add_parser("serve", help="run the daemon and the web UI")
    serve_p.add_argument("--host")
    serve_p.add_argument("--port", type=int)
    serve_p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        print(f"dlc: configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        return args.func(args, cfg)
    except DaemonUnavailable as exc:
        print(f"dlc: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"dlc: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())