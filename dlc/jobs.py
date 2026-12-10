"""Job state machine and the SQLite store that holds it.

Only the daemon writes. The CLI opens the same file read-only: that single rule is why
the status a terminal prints and the status a browser renders cannot disagree, and it
removes the two-writer class of bug from a file that has one authoritative queue.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STATES = ("queued", "downloading", "postprocessing", "done", "failed", "cancelled")
ACTIVE_STATES = ("queued", "downloading", "postprocessing")
TERMINAL_STATES = ("done", "failed", "cancelled")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    url         TEXT NOT NULL,
    options     TEXT NOT NULL DEFAULT '{}',
    state       TEXT NOT NULL,
    progress    TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    outfile     TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_state_created ON jobs(state, created_at);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    url: str
    state: str
    options: dict[str, Any] = field(default_factory=dict)
    progress: dict[str, Any] | None = None
    attempts: int = 0
    error: str | None = None
    outfile: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def finished(self) -> bool:
        return self.state in TERMINAL_STATES

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Store:
    """Thread-safe SQLite store. `writable=False` refuses every mutation."""

    def __init__(self, path: Path | str, writable: bool = False):
        self.path = Path(path)
        self.writable = writable
        self._lock = threading.RLock()
        if writable:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            if writable:
                self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ---- reads -------------------------------------------------------------
    def _row(self, row: sqlite3.Row) -> Job:
        return Job(
            id=row["id"],
            url=row["url"],
            state=row["state"],
            options=json.loads(row["options"] or "{}"),
            progress=json.loads(row["progress"]) if row["progress"] else None,
            attempts=row["attempts"],
            error=row["error"],
            outfile=row["outfile"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, state: str | None = None, limit: int = 50) -> list[Job]:
        params: list[Any] = []
        if state == "active":
            sql = "SELECT * FROM jobs WHERE state IN ('queued', 'downloading', 'postprocessing')"
        elif state:
            sql = "SELECT * FROM jobs WHERE state = ?"
            params.append(state)
        else:
            sql = "SELECT * FROM jobs"
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def recent(self, limit: int = 50) -> list[Job]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state").fetchall()
        return {r["state"]: r["n"] for r in rows}

    # ---- writes ------------------------------------------------------------
    def _require_writable(self) -> None:
        if not self.writable:
            raise PermissionError("this store handle is read-only; only the daemon writes jobs")

    def add(self, url: str, options: dict[str, Any] | None = None) -> Job:
        self._require_writable()
        job_id = secrets.token_hex(6)
        stamp = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO jobs (id, url, options, state, progress, attempts, created_at, updated_at)"
                " VALUES (?, ?, ?, 'queued', NULL, 0, ?, ?)",
                (job_id, url, json.dumps(options or {}), stamp, stamp),
            )
            self._conn.commit()
        job = self.get(job_id)
        assert job is not None
        return job

    def update(self, job_id: str, **fields: Any) -> None:
        self._require_writable()
        allowed = {"state", "progress", "attempts", "error", "outfile"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update {sorted(unknown)}")
        if "state" in fields and fields["state"] not in STATES:
            raise ValueError(f"invalid state {fields['state']!r}")
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key == "progress" and value is not None:
                value = json.dumps(value)
            assignments.append(f"{key} = ?")
            values.append(value)
        assignments.append("updated_at = ?")
        values.append(_now())
        values.append(job_id)
        with self._lock:
            self._conn.execute(f"UPDATE jobs SET {', '.join(assignments)} WHERE id = ?", values)
            self._conn.commit()

    def recover(self) -> int:
        """A row that was mid-flight when the process died is failed, not resumed."""
        self._require_writable()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE jobs SET state = 'failed', error = ?, updated_at = ?"
                " WHERE state IN ('downloading', 'postprocessing')",
                ("interrupted by a restart", _now()),
            )
            self._conn.commit()
        return cur.rowcount

    def requeue(self, job_ids: Iterable[str]) -> int:
        self._require_writable()
        count = 0
        for job_id in job_ids:
            with self._lock:
                cur = self._conn.execute(
                    "UPDATE jobs SET state = 'queued', error = NULL, updated_at = ?"
                    " WHERE id = ? AND state IN ('failed', 'cancelled')",
                    (_now(), job_id),
                )
                self._conn.commit()
            count += cur.rowcount
        return count

    def close(self) -> None:
        with self._lock:
            self._conn.close()
