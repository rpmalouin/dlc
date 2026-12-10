from __future__ import annotations

from dlc import engine, status
from dlc.jobs import Job


def _job(state: str, progress: dict) -> Job:
    return Job(id="j", url="u", state=state, progress=progress)


def test_translate_carries_playlist_position_and_title():
    event = engine.translate_progress(
        {
            "status": "downloading",
            "downloaded_bytes": 5,
            "total_bytes": 10,
            "info_dict": {"title": "Track One", "playlist_index": 3, "n_entries": 24},
        }
    )
    assert event["title"] == "Track One"
    assert event["playlist_index"] == 3
    assert event["playlist_count"] == 24


def test_detail_names_the_track_instead_of_only_the_stage():
    job = _job(
        "postprocessing",
        {"postprocessor": "MoveFiles", "playlist_index": 3, "playlist_count": 24, "title": "Track One"},
    )
    line = status.detail(job)
    assert "3/24" in line and "MoveFiles" in line and "Track One" in line


def test_detail_shows_position_while_downloading():
    job = _job(
        "downloading",
        {
            "downloaded_bytes": 50,
            "total_bytes": 100,
            "speed": 1024 * 1024,
            "playlist_index": 7,
            "playlist_count": 24,
            "title": "Track Seven",
        },
    )
    line = status.detail(job)
    assert line.startswith("7/24")
    assert "50.0%" in line
    assert "Track Seven" in line


def test_detail_without_playlist_data_is_unchanged():
    job = _job("downloading", {"downloaded_bytes": 1, "total_bytes": 2})
    line = status.detail(job)
    assert line == "50.0%"

def test_done_without_a_file_says_why():
    """An archive skip is a success with nothing to show, not a mystery."""
    job = Job(id="j", url="u", state="done", outfile=None, error=None)
    assert "archive" in status.detail(job)
