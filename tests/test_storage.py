"""The Storage page: how much the data folders hold, and deleting the files renders leave in data/renders."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.main as main
from app.jobs import Job, JobManager
from app.render import RenderSettings
from app.storage import tree_size


@pytest.fixture
def data(tmp_path, monkeypatch):
    for name in ("demos", "output", "renders"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DEMOS_DIR", tmp_path / "demos")
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path / "output")
    monkeypatch.setattr(main, "RENDERS_DIR", tmp_path / "renders")
    manager = JobManager.__new__(JobManager)  # no worker threads: these jobs never run
    manager.jobs = {}
    monkeypatch.setattr(main, "jobs", manager)
    return tmp_path


def render_files(data: Path, job_id: str, size: int = 100) -> Path:
    raw = data / "renders" / job_id / "raw"
    raw.mkdir(parents=True)
    (raw / "1.mp4").write_bytes(b"x" * size)
    return raw.parent


def job(job_id: str, status: str) -> Job:
    j = Job(id=job_id, demo_path="match.dem", match=SimpleNamespace(map_name="de_mirage"), steamid="1",
            player_name="me", highlights=[], settings=RenderSettings(), status=status)
    main.jobs.jobs[job_id] = j
    return j


@pytest.fixture
def four_renders(data):
    """One of each kind: video finished, no video, running, and failed (can be retried)."""
    folders = {name: render_files(data, name) for name in ("finished", "leftover", "running", "failed")}
    (data / "output" / "de_nuke_diaS_finished.mp4").write_bytes(b"x" * 7)
    job("running", "recording")
    job("failed", "error")
    return folders


def test_storage_adds_up_the_folders_and_what_clean_up_would_free(data, four_renders):
    (data / "demos" / "abc_match.dem").write_bytes(b"x" * 5)
    (data / "demos" / "index.json").write_text("{}")
    s = main.storage()
    assert s["videos"] == {"size": 7, "count": 1} and s["demos"] == {"size": 5, "count": 1}
    assert s["renders"]["size"] == 400 and s["renders"]["freeable"] == 200
    items = {r["id"]: r for r in s["renders"]["items"]}
    assert {k: r["state"] for k, r in items.items()} == {
        "finished": "done", "leftover": "no_video", "running": "active", "failed": "failed"}
    # named after the video in the library (earlier session) or the job (this session)
    assert (items["finished"]["player"], items["finished"]["map"]) == ("diaS", "de_nuke")
    assert (items["failed"]["player"], items["failed"]["map"]) == ("me", "de_mirage")
    assert "player" not in items["leftover"]


def test_clean_up_keeps_running_and_retryable_renders(data, four_renders):
    assert main.clean_storage() == {"freed": 200, "removed": 2}
    assert {name: p.exists() for name, p in four_renders.items()} == {
        "finished": False, "leftover": False, "running": True, "failed": True}
    assert (data / "output" / "de_nuke_diaS_finished.mp4").exists()
    assert main.clean_storage() == {"freed": 0, "removed": 0}


def test_deleting_a_failed_renders_files_makes_retry_record_again(data, four_renders):
    failed = main.jobs.jobs["failed"]
    failed.recorded[("a", 0)] = four_renders["failed"] / "raw" / "1.mp4"
    failed.segments = []
    assert main.delete_render_files("failed") == {"freed": 100}
    assert not four_renders["failed"].exists()
    assert failed.recorded == {} and failed.segments is None


def test_a_running_renders_files_cant_be_deleted(data, four_renders):
    with pytest.raises(HTTPException) as e:
        main.delete_render_files("running")
    assert e.value.status_code == 409 and four_renders["running"].exists()


def test_render_files_cant_escape_the_renders_folder(data, four_renders):
    for name in ("..", ".", "../output", r"..\output", "", "nope"):
        with pytest.raises(HTTPException) as e:
            main.delete_render_files(name)
        assert e.value.status_code == 404
    assert (data / "output").is_dir() and all(p.exists() for p in four_renders.values())


def test_deleting_a_video_takes_its_json_too(data):
    video = data / "output" / "de_nuke_me_abc123.mp4"
    video.write_bytes(b"x" * 9)
    video.with_suffix(".json").write_text("{}")
    (data / "secret.mp4").write_bytes(b"x")
    with pytest.raises(HTTPException):
        main.delete_saved_video("../secret.mp4")
    assert main.delete_saved_video(video.name) == {"freed": 9}
    assert list((data / "output").iterdir()) == [] and (data / "secret.mp4").exists()


def test_a_missing_folder_is_empty(tmp_path):
    assert tree_size(tmp_path / "nope") == 0
