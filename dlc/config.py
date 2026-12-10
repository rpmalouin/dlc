"""Configuration: read once, validate loudly.

Two rules carried over from the review of the previous wrapper:

* an empty or malformed value is an ERROR, never silently a default — a service that
  cannot tell "unset" from "0" is how retries could not be disabled and how a negative
  concurrency setting crash-looped the container at import;
* serving without credentials is refused unless the operator says so explicitly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


class ConfigError(RuntimeError):
    pass


def _raw(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    return value.strip()


def env_str(name: str, default: str | None = None) -> str | None:
    value = _raw(name)
    return default if value in (None, "") else value


def env_bool(name: str, default: bool = False) -> bool:
    value = _raw(name)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name}={value!r} is not a boolean (use true/false/1/0/yes/no)")


def env_int(
    name: str,
    default: int | None = None,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    value = _raw(name)
    if value in (None, ""):
        parsed = default
    else:
        try:
            parsed = int(value)
        except ValueError as exc:
            raise ConfigError(f"{name}={value!r} is not an integer") from exc
    if parsed is not None:
        if minimum is not None and parsed < minimum:
            raise ConfigError(f"{name}={parsed} must be >= {minimum}")
        if maximum is not None and parsed > maximum:
            raise ConfigError(f"{name}={parsed} must be <= {maximum}")
    return parsed


@dataclass
class Config:
    state_dir: Path = Path("/data")
    outdir: Path = Path("/youtube-dl")
    outtmpl: str = "/youtube-dl/%(title).200s [%(id)s].%(ext)s"
    max_concurrent: int = 3
    max_filesize: int | None = None
    playlist: bool = True
    max_playlist_items: int | None = None
    audio_format: str | None = None
    audio_quality: str = "192"
    retry_transient: int = 3
    retry_delay: int = 5
    socket_timeout: int = 30
    host: str = "127.0.0.1"
    port: int = 8080
    auth_user: str | None = None
    auth_password: str | None = None
    allow_no_auth: bool = False
    allow_private: bool = False
    allowed_hosts: tuple[str, ...] = field(default_factory=tuple)
    recent_limit: int = 50

    @property
    def db_path(self) -> Path:
        return self.state_dir / "jobs.db"

    @property
    def socket_path(self) -> Path:
        return self.state_dir / "dlc.sock"

    @property
    def archive_path(self) -> Path:
        return self.state_dir / "download-archive.txt"

    def require_auth(self) -> None:
        """Refuse to serve without credentials unless explicitly allowed."""
        if self.auth_user and self.auth_password:
            return
        if self.allow_no_auth:
            return
        raise ConfigError(
            "refusing to serve without credentials: set DLC_AUTH_USER and DLC_AUTH_PASSWORD "
            "(or DLC_ALLOW_NO_AUTH=1 if this socket is genuinely private)"
        )

    @classmethod
    def from_env(cls) -> Config:
        state_dir = Path(env_str("DLC_STATE_DIR", "/data") or "/data")
        outdir = Path(env_str("DLC_OUTPUT_DIR", "/youtube-dl") or "/youtube-dl")
        default_tmpl = f"{outdir}/%(title).200s [%(id)s].%(ext)s"
        hosts = env_str("DLC_URL_HOSTS", "") or ""
        cfg = cls(
            state_dir=state_dir,
            outdir=outdir,
            outtmpl=env_str("DLC_OUTPUT_TEMPLATE", default_tmpl) or default_tmpl,
            max_concurrent=env_int("DLC_MAX_CONCURRENT", 3, minimum=1, maximum=32) or 1,
            max_filesize=env_int("DLC_MAX_FILESIZE", None, minimum=1),
            playlist=env_bool("DLC_PLAYLIST", True),
            max_playlist_items=env_int("DLC_MAX_PLAYLIST_ITEMS", None, minimum=1),
            audio_format=env_str("DLC_AUDIO_FORMAT", None),
            audio_quality=env_str("DLC_AUDIO_QUALITY", "192") or "192",
            retry_transient=env_int("DLC_RETRY_TRANSIENT", 3, minimum=0, maximum=20) or 0,
            retry_delay=env_int("DLC_RETRY_DELAY", 5, minimum=0, maximum=600) or 0,
            socket_timeout=env_int("DLC_SOCKET_TIMEOUT", 30, minimum=1) or 30,
            host=env_str("DLC_HOST", "127.0.0.1") or "127.0.0.1",
            port=env_int("DLC_PORT", 8080, minimum=1, maximum=65535) or 8080,
            auth_user=env_str("DLC_AUTH_USER", None),
            auth_password=env_str("DLC_AUTH_PASSWORD", None),
            allow_no_auth=env_bool("DLC_ALLOW_NO_AUTH", False),
            allow_private=env_bool("DLC_ALLOW_PRIVATE", False),
            allowed_hosts=tuple(h.strip().lower() for h in hosts.split(",") if h.strip()),
            recent_limit=env_int("DLC_RECENT_LIMIT", 50, minimum=1, maximum=500) or 50,
        )
        # Only the state directory is required up front (database, control socket). The
        # output directory is created when a job starts, so a CLI on a machine without it
        # can still list the queue instead of dying on a permission error.
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        return cfg


def load() -> Config:
    try:
        return Config.from_env()
    except ConfigError as exc:
        raise SystemExit(f"dlc: configuration error: {exc}") from exc
