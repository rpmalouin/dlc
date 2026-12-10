"""The engine adapter: everything that touches yt-dlp lives here.

The status a caller sees is yt-dlp's own event stream (`progress_hooks`,
`postprocessor_hooks`), translated into the job states — not a guess parsed out of a log.
Cancellation is a hook that raises, which is how yt-dlp itself aborts a transfer.
"""

from __future__ import annotations

import ipaddress
import socket
from collections import deque
from collections.abc import Callable
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError, YoutubeDLError

from .config import Config

DEFAULT_FORMAT = "bestvideo+bestaudio/best"
AUDIO_FORMAT = "bestaudio/best"

ProgressSink = Callable[[dict[str, Any]], None]


class UrlRejected(ValueError):
    pass


class JobResult(NamedTuple):
    outfile: str | None
    errors: list[str]


def validate_url(url: str, allow_private: bool = False, allowed_hosts: tuple[str, ...] = ()) -> str:
    """http(s) only, and no private/loopback target unless the operator opted in.

    The previous wrapper handed whatever arrived to yt-dlp, which made the service an
    authenticated SSRF proxy into the LAN (and echoed the fetched text back in the UI).
    """
    candidate = (url or "").strip()
    if not candidate:
        raise UrlRejected("a url is required")
    if "\n" in candidate or "\r" in candidate:
        raise UrlRejected("the url contains a line break")
    parts = urlsplit(candidate)
    if parts.scheme not in ("http", "https"):
        raise UrlRejected(f"unsupported scheme {parts.scheme!r}: only http and https are accepted")
    host = parts.hostname
    if not host:
        raise UrlRejected("the url has no host")
    if allowed_hosts and not any(host == h or host.endswith("." + h) for h in allowed_hosts):
        raise UrlRejected(f"host {host!r} is not in DLC_URL_HOSTS")
    if allow_private:
        return candidate
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UrlRejected(f"cannot resolve {host!r}: {exc}") from exc
    for info in infos:
        try:
            address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        except ValueError:
            continue
        if address.is_private or address.is_loopback or address.is_link_local or address.is_multicast or address.is_reserved:
            raise UrlRejected(
                f"{host!r} resolves to {address}, a private or loopback address; "
                "set DLC_ALLOW_PRIVATE=1 if that is genuinely what you want to download from"
            )
    return candidate


class JobLogger:
    """yt-dlp's logger interface, keeping the last lines for the failure message."""

    def __init__(self) -> None:
        self.lines: deque[str] = deque(maxlen=50)

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        self.lines.append(message)

    def warning(self, message: str) -> None:
        self.lines.append(f"WARNING: {message}")

    def error(self, message: str) -> None:
        self.lines.append(f"ERROR: {message}")

    def summary(self) -> str:
        errors = [line for line in self.lines if line.startswith(("ERROR:", "WARNING:"))]
        return "\n".join(errors[-3:]) or ("\n".join(list(self.lines)[-3:]) or "download failed")


def build_params(cfg: Config, options: dict[str, Any], logger: JobLogger | None = None) -> dict[str, Any]:
    """Translate job options into yt-dlp params. No request value reaches a risky key."""
    playlist = options.get("playlist")
    noplaylist = not (cfg.playlist if playlist is None else bool(playlist))
    audio = options.get("audio") or cfg.audio_format
    fmt = options.get("format") or DEFAULT_FORMAT
    if audio:
        # Asking for audio must not fetch the video stream and throw it away.
        fmt = AUDIO_FORMAT
    params: dict[str, Any] = {
        "format": fmt,
        "outtmpl": {"default": cfg.outtmpl},
        "noplaylist": noplaylist,
        "download_archive": str(cfg.archive_path),
        "max_filesize": cfg.max_filesize,
        "socket_timeout": cfg.socket_timeout,
        "retries": 3,
        "fragment_retries": 3,
        # A failed item in a playlist is logged and skipped, not fatal for the whole job;
        # the worker still catches YoutubeDLError for the failures that are fatal.
        "ignoreerrors": "only_download",
        "quiet": True,
        "noprogress": True,
        "no_color": True,
        "postprocessors": [],
    }
    if noplaylist:
        params["playlist_items"] = "1"
    elif cfg.max_playlist_items:
        params["playlistend"] = cfg.max_playlist_items
    if audio:
        params["postprocessors"].append(
            {"key": "FFmpegExtractAudio", "preferredcodec": audio, "preferredquality": cfg.audio_quality}
        )
    if logger is not None:
        params["logger"] = logger
    return params


def translate_progress(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep the fields a UI can act on; drop yt-dlp's internal dict payloads."""
    out: dict[str, Any] = {}
    for key in (
        "downloaded_bytes",
        "total_bytes",
        "total_bytes_estimate",
        "speed",
        "eta",
        "elapsed",
        "filename",
        "tmpfilename",
        "fragment_index",
        "fragment_count",
    ):
        value = raw.get(key)
        if value is not None:
            out[key] = value
    info = raw.get("info_dict") or {}
    if info.get("title"):
        out["title"] = info["title"]
    for key in ("playlist_index",):
        if info.get(key) is not None:
            out[key] = info[key]
    count = info.get("n_entries") or info.get("playlist_count")
    if count:
        out["playlist_count"] = count
    status = raw.get("status")
    if status == "downloading":
        out["state"] = "downloading"
    elif status == "finished":
        out["state"] = "postprocessing"
    return out


def run_job(
    cfg: Config,
    job_id: str,
    url: str,
    options: dict[str, Any],
    on_progress: ProgressSink,
    cancel,
    logger: JobLogger | None = None,
) -> JobResult:
    """Run one URL to completion.

    Returns the finished filename (when the engine reported one) plus any error lines the
    engine emitted. `ignoreerrors='only_download'` keeps one bad playlist item from killing
    the whole job, but it also means such failures never raise — so the error lines are the
    only signal, and the caller decides whether the job failed.
    """
    logger = logger or JobLogger()
    cfg.outdir.mkdir(parents=True, exist_ok=True)
    params = build_params(cfg, options, logger)
    finished_file: dict[str, str | None] = {"path": None}

    def _check_cancel() -> None:
        if cancel.is_set():
            raise DownloadCancelled("cancelled by request")

    def progress_hook(d: dict[str, Any]) -> None:
        _check_cancel()
        event = translate_progress(d)
        if d.get("status") == "finished" and d.get("filename"):
            finished_file["path"] = d["filename"]
        on_progress(event)

    def postprocessor_hook(d: dict[str, Any]) -> None:
        _check_cancel()
        event: dict[str, Any] = {
            "state": "postprocessing",
            "postprocessor": d.get("postprocessor"),
            "postprocessor_status": d.get("status"),
        }
        info = d.get("info_dict") or {}
        if info.get("title"):
            event["title"] = info["title"]
        if info.get("playlist_index") is not None:
            event["playlist_index"] = info["playlist_index"]
        count = info.get("n_entries") or info.get("playlist_count")
        if count:
            event["playlist_count"] = count
        on_progress(event)

    params["progress_hooks"] = [progress_hook]
    params["postprocessor_hooks"] = [postprocessor_hook]

    _check_cancel()
    with yt_dlp.YoutubeDL(params) as ydl:  # pyright: ignore[reportArgumentType]
        ydl.download([url])

    errors = [line for line in logger.lines if line.startswith("ERROR:")]
    return JobResult(outfile=finished_file["path"], errors=errors)


__all__ = [
    "AUDIO_FORMAT",
    "DEFAULT_FORMAT",
    "DownloadCancelled",
    "DownloadError",
    "JobLogger",
    "JobResult",
    "UrlRejected",
    "YoutubeDLError",
    "build_params",
    "run_job",
    "translate_progress",
    "validate_url",
]
