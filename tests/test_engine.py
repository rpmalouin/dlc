from __future__ import annotations

import pytest

from dlc import engine, status


def test_validate_url_accepts_public_https():
    assert engine.validate_url("https://example.com/watch?v=1") == "https://example.com/watch?v=1"


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "ftp://example.com/x", "not a url", ""])
def test_validate_url_rejects_non_http(bad):
    with pytest.raises(engine.UrlRejected):
        engine.validate_url(bad)


def test_validate_url_rejects_private_unless_allowed():
    with pytest.raises(engine.UrlRejected):
        engine.validate_url("http://127.0.0.1:8080/clip.mp4")
    assert engine.validate_url("http://127.0.0.1:8080/clip.mp4", allow_private=True)


def test_validate_url_rejects_line_breaks_and_foreign_hosts():
    with pytest.raises(engine.UrlRejected):
        engine.validate_url("https://example.com/x\nHost: evil")
    with pytest.raises(engine.UrlRejected):
        engine.validate_url("https://example.org/x", allowed_hosts=("youtube.com",))
    assert engine.validate_url("https://www.youtube.com/x", allowed_hosts=("youtube.com",))


def test_audio_request_does_not_fetch_the_video_stream(make_config):
    cfg = make_config()
    params = engine.build_params(cfg, {"audio": "mp3"})
    assert params["format"] == engine.AUDIO_FORMAT
    assert params["postprocessors"][0]["preferredcodec"] == "mp3"


def test_video_request_uses_default_format(make_config):
    cfg = make_config()
    params = engine.build_params(cfg, {})
    assert params["format"] == engine.DEFAULT_FORMAT
    assert params["postprocessors"] == []


def test_playlist_controls_map_to_yt_dlp_params(make_config):
    cfg = make_config(max_playlist_items=25)
    alone = engine.build_params(cfg, {"playlist": False})
    assert alone["noplaylist"] is True and alone["playlist_items"] == "1"
    listed = engine.build_params(cfg, {"playlist": True})
    assert listed["noplaylist"] is False and listed["playlistend"] == 25


def test_translate_progress_marks_states():
    downloading = engine.translate_progress(
        {"status": "downloading", "downloaded_bytes": 10, "total_bytes": 100, "speed": 1.5,
         "_percent_str": "10%", "eta": 3}
    )
    assert downloading["state"] == "downloading"
    assert "_percent_str" not in downloading
    assert engine.translate_progress({"status": "finished", "filename": "/tmp/a.mp4"})["state"] == "postprocessing"


def test_percent_uses_fragments_when_bytes_are_unknown():
    assert status.percent({"fragment_index": 5, "fragment_count": 10}) == 50.0
    assert status.percent({"downloaded_bytes": 50, "total_bytes_estimate": 200}) == 25.0
    assert status.percent({}) is None
