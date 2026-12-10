"""One renderer for both front ends.

The CLI prints `render_line(job)`; the web view renders `to_json(job)`. Keeping the
formatting here is what makes "the number in the terminal" and "the number in the
browser" the same number rather than two separate guesses at the engine's state.
"""

from __future__ import annotations

from typing import Any

from .jobs import Job


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def percent(progress: dict[str, Any] | None) -> float | None:
    """Percentage from bytes when known, else from fragments, else None.

    yt-dlp's native HLS/DASH downloads report fragment counters instead of byte
    counts, and external downloaders report neither. Returning None is deliberate:
    a UI that invents 0% for those cases is lying about the engine's knowledge.
    """
    if not progress:
        return None
    done = _num(progress.get("downloaded_bytes"))
    total = _num(progress.get("total_bytes")) or _num(progress.get("total_bytes_estimate"))
    if done is not None and total:
        return max(0.0, min(100.0, done * 100.0 / total))
    index = _num(progress.get("fragment_index"))
    count = _num(progress.get("fragment_count"))
    if index is not None and count:
        return max(0.0, min(100.0, index * 100.0 / count))
    return None


def human_bytes(value: float | None) -> str | None:
    if value is None:
        return None
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return None


def human_speed(value: float | None) -> str | None:
    formatted = human_bytes(value)
    return f"{formatted}/s" if formatted else None


def human_eta(value: float | None) -> str | None:
    if value is None:
        return None
    seconds = int(value)
    if seconds < 0:
        return None
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def position(progress: dict[str, Any] | None) -> str:
    """`3/24 ` when the engine told us where we are in a playlist, else empty."""
    progress = progress or {}
    index = _num(progress.get("playlist_index"))
    count = _num(progress.get("playlist_count"))
    if index is None or not count:
        return ""
    return f"{int(index)}/{int(count)} "


def detail(job: Job) -> str:
    """The one-line state detail shared by CLI and web."""
    if job.state in ("downloading", "postprocessing"):
        progress = job.progress or {}
        where = position(progress)
        title = (progress.get("title") or "").strip()
        if len(title) > 48:
            title = title[:47] + "\u2026"
        bits: list[str] = []
        if job.state == "postprocessing":
            stage = progress.get("postprocessor") or "postprocessing"
            bits = [f"{where}{stage}".strip()]
        else:
            pct = percent(progress)
            bits.append(f"{where}{pct:5.1f}%" if pct is not None else f"{where}  --  ")
            speed = human_speed(_num(progress.get("speed")))
            if speed:
                bits.append(speed)
            eta = human_eta(_num(progress.get("eta")))
            if eta:
                bits.append(f"eta {eta}")
        if title:
            bits.append(title)
        return " ".join(bits).strip()
    if job.state == "failed":
        return (job.error or "failed").splitlines()[0][:120]
    if job.state == "done":
        # No output file and no error means the download archive already had it.
        return job.outfile or "already downloaded (skipped by the archive)"
    if job.state == "cancelled":
        return job.error or "cancelled"
    return "waiting for a slot"


def render_line(job: Job) -> str:
    return f"{job.id}  {job.state:<14}  {detail(job)}"


def to_json(job: Job) -> dict[str, Any]:
    progress = job.progress or {}
    return {
        "id": job.id,
        "url": job.url,
        "state": job.state,
        "percent": percent(progress),
        "downloaded_bytes": progress.get("downloaded_bytes"),
        "total_bytes": progress.get("total_bytes") or progress.get("total_bytes_estimate"),
        "speed": _num(progress.get("speed")),
        "eta": _num(progress.get("eta")),
        "postprocessor": progress.get("postprocessor"),
        "title": progress.get("title"),
        "playlist_index": progress.get("playlist_index"),
        "playlist_count": progress.get("playlist_count"),
        "filename": job.outfile or progress.get("filename"),
        "attempts": job.attempts,
        "error": job.error,
        "detail": detail(job),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }
