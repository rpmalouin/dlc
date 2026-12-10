from __future__ import annotations

import base64

import pytest
from starlette.testclient import TestClient

from dlc.jobs import Store
from dlc.web import build_app
from dlc.worker import Coordinator


def client_for(app) -> TestClient:
    token = base64.b64encode(b"user:secret").decode()
    return TestClient(app, headers={"authorization": f"Basic {token}"})


@pytest.fixture
def web(make_config, media_server):
    cfg = make_config()
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    coordinator.start()
    app = build_app(cfg, store, coordinator)
    try:
        yield cfg, store, coordinator, app
    finally:
        coordinator.stop()
        store.close()


def test_unauthenticated_is_refused(web):
    _, _, _, app = web
    client = TestClient(app)
    assert client.get("/youtube-dl").status_code == 401
    assert client.get("/youtube-dl/status.json").status_code == 401


def test_authenticated_page_renders(web):
    _, _store, _, app = web
    client = client_for(app)
    response = client.get("/youtube-dl")
    assert response.status_code == 200
    assert "download queue" in response.text


def test_cross_origin_post_is_refused(web, media_server):
    _, _, _, app = web
    client = client_for(app)
    response = client.post(
        "/youtube-dl/q",
        data={"url": f"{media_server}/clip.mp4"},
        headers={"origin": "http://evil.test"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_queue_post_creates_a_job_and_status_agrees(web, media_server):
    _, _, _, app = web
    client = client_for(app)
    response = client.post(
        "/youtube-dl/q", data={"url": f"{media_server}/clip.mp4"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "added=" in response.headers["location"]
    payload = client.get("/youtube-dl/status.json").json()
    assert len(payload["jobs"]) == 1
    assert payload["jobs"][0]["state"] in ("queued", "downloading", "postprocessing", "done")


def test_bad_url_is_reported_not_queued(web):
    _, _store, _, app = web
    client = client_for(app)
    response = client.post(
        "/youtube-dl/q", data={"url": "file:///etc/passwd"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "error=" in response.headers["location"]
    assert _store.counts().get("queued", 0) == 0


def test_serve_without_credentials_refuses_to_build(make_config):
    cfg = make_config(auth_user=None, auth_password=None)
    store = Store(cfg.db_path, writable=True)
    coordinator = Coordinator(cfg, store)
    with pytest.raises(Exception) as excinfo:
        build_app(cfg, store, coordinator)
    assert "credentials" in str(excinfo.value)
    store.close()

def test_form_defaults_to_a_single_video(web):
    """A radio/mix link must not quietly expand to every entry."""
    _, _, _, app = web
    page = client_for(app).get("/youtube-dl").text
    select = page.split('<select name="playlist"', 1)[1].split("</select>", 1)[0]
    assert select.index('value="0"') < select.index('value="1"')
