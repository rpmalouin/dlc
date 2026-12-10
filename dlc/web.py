"""The web front end: the same store and the same queue as the CLI.

Auth is fail-closed (the app refuses to be built without a credential pair), the queue
POST checks Origin, and every URL goes through engine.validate_url before it is queued.
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from . import status as statusmod
from .config import Config
from .engine import UrlRejected
from .jobs import Store
from .worker import Coordinator

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class BasicAuth:
    """Outermost ASGI middleware: every route sits behind the same check."""

    def __init__(self, app, username: str, password: str):
        self.app = app
        self.expected = base64.b64encode(f"{username}:{password}".encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        provided = b""
        for key, value in scope["headers"]:
            if key == b"authorization":
                provided = value.strip()
                break
        if provided[:6].lower() == b"basic " and secrets.compare_digest(provided[6:], self.expected):
            return await self.app(scope, receive, send)
        response = PlainTextResponse(
            "Authentication required\n",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="dlc"'},
        )
        await response(scope, receive, send)


def _same_origin(request: Request) -> bool:
    """Reject a cross-site form post. Basic credentials are ambient, so this matters."""
    origin = request.headers.get("origin")
    if not origin:
        return True  # non-browser client (curl, the CLI): no ambient credential to abuse
    host = request.headers.get("host", "")
    return origin.split("://", 1)[-1].rstrip("/") == host


def build_app(cfg: Config, store: Store, coordinator: Coordinator) -> Any:
    cfg.require_auth()

    async def redirect_root(request: Request) -> RedirectResponse:
        return RedirectResponse("/youtube-dl", status_code=307)

    async def queue_page(request: Request) -> HTMLResponse:
        jobs = [statusmod.to_json(job) for job in store.recent(cfg.recent_limit)]
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "jobs": jobs,
                "added": request.query_params.get("added"),
                "error": request.query_params.get("error"),
                "counts": store.counts(),
            },
        )

    async def queue_add(request: Request) -> Any:
        if not _same_origin(request):
            return PlainTextResponse("cross-origin request refused\n", status_code=403)
        form = await request.form()
        url = form.get("url")
        if not isinstance(url, str):
            return RedirectResponse("/youtube-dl?error=url+is+required", status_code=303)
        options: dict[str, Any] = {}
        audio = form.get("audio")
        if isinstance(audio, str) and audio.strip():
            options["audio"] = audio.strip()
        playlist = form.get("playlist")
        if isinstance(playlist, str) and playlist.strip():
            options["playlist"] = playlist.strip().lower() in ("1", "true", "yes", "on")
        try:
            job = coordinator.submit(url, options)
        except UrlRejected as exc:
            return RedirectResponse(f"/youtube-dl?error={_quote(str(exc))}", status_code=303)
        return RedirectResponse(f"/youtube-dl?added={_quote(job.id)}", status_code=303)

    async def queue_cancel(request: Request) -> Any:
        if not _same_origin(request):
            return PlainTextResponse("cross-origin request refused\n", status_code=403)
        job_id = request.path_params["job_id"]
        coordinator.cancel(job_id)
        return RedirectResponse("/youtube-dl", status_code=303)

    async def status_json(request: Request) -> JSONResponse:
        jobs = [statusmod.to_json(job) for job in store.recent(cfg.recent_limit)]
        return JSONResponse({"jobs": jobs, "counts": store.counts(), "depth": coordinator.depth()})

    async def events(request: Request) -> StreamingResponse:
        async def gen():
            previous: str | None = None
            while True:
                if await request.is_disconnected():
                    break
                payload = json.dumps([statusmod.to_json(job) for job in store.recent(cfg.recent_limit)])
                if payload != previous:
                    previous = payload
                    yield f"data: {payload}\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(
            gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    app = Starlette(
        debug=False,
        routes=[
            Route("/", redirect_root),
            Route("/youtube-dl", queue_page),
            Route("/youtube-dl/q", queue_add, methods=["POST"]),
            Route("/youtube-dl/status.json", status_json),
            Route("/youtube-dl/events", events),
            Route("/youtube-dl/cancel/{job_id}", queue_cancel, methods=["POST"]),
        ],
    )
    return BasicAuth(app, cfg.auth_user or "", cfg.auth_password or "")


def _quote(value: str) -> str:
    from urllib.parse import quote_plus

    return quote_plus(value)
