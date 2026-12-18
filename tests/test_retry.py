"""Retrying failed CS2 runs: automatic retries keep what was recorded, and a failed job can be run again."""
import threading
import time
from types import SimpleNamespace
from pathlib import Path

import pytest

import app.jobs as jobs_mod
import app.render as render_mod
from app.hlae import complete_segments
from app.highlights import Highlight, Segment
from app.render import RenderError, RenderSettings, render


def hl(hid, n_segments=1):
    segs = [Segment(1000 * (i + 1), 1000 * (i + 1) + 500) for i in range(n_segments)]
    return Highlight(hid, 1, [], 0, hid, [], None, segs)


class FakeRecorder:
    """Stands in for one CS2 run: records the segments given, failing as told on each call."""

    def __init__(self, failures):
        self.failures = list(failures)  # per call: None (records all), or (segments to record first, error)
        self.calls = []

    def __call__(self, demo, steamid, name, highlights, out_dir, settings, log, done):
        todo = [(h.id, i) for h in highlights for i in range(len(h.segments)) if (h.id, i) not in done]
        self.calls.append(todo)
        failure = self.failures.pop(0) if self.failures else None
        for key in (todo if failure is None else todo[: failure[0]]):
            done[key] = Path(f"{key[0]}-{key[1]}.mp4")
        if failure is not None:
            raise failure[1]


@pytest.fixture
def recorder(monkeypatch):
    def make(*failures):
        rec = FakeRecorder(failures)
        monkeypatch.setenv("CS2HL_RENDER_MODE", "hlae")
        monkeypatch.setattr("app.hlae.render_hlae", rec)
        return rec
    return make


def run(highlights, retries=2, done=None):
    log, waits = [], []
    out = render("match.dem", "1", "me", highlights, Path("raw"), RenderSettings(), log.append,
                 done=done, retries=retries, sleep=waits.append)
    return out, log, waits


def test_a_crash_is_retried_and_only_the_missing_segments_are_recorded_again(recorder):
    rec = recorder((1, RenderError("CS2 crashed", retryable=True)))
    out, log, waits = run([hl("a"), hl("b"), hl("c")])
    assert rec.calls == [[("a", 0), ("b", 0), ("c", 0)], [("b", 0), ("c", 0)]]
    assert [(s.highlight_id, s.index) for s in out] == [("a", 0), ("b", 0), ("c", 0)]
    assert waits == [render_mod.RETRY_DELAY]
    assert any("retry 1/2" in line for line in log)


def test_gives_up_after_the_last_retry(recorder):
    err = RenderError("CS2 crashed", retryable=True)
    rec = recorder((0, err), (0, err), (0, err))
    with pytest.raises(RenderError, match="crashed"):
        run([hl("a")], retries=2)
    assert len(rec.calls) == 3


def test_errors_a_retry_cant_fix_fail_at_once(recorder):
    rec = recorder((0, RenderError("the FACEIT anti-cheat is running")))
    with pytest.raises(RenderError, match="FACEIT"):
        run([hl("a")])
    assert len(rec.calls) == 1


def test_nothing_is_recorded_when_every_segment_is_done(recorder):
    rec = recorder()
    out, log, _ = run([hl("a", 2)], done={("a", 0): Path("x.mp4"), ("a", 1): Path("y.mp4")})
    assert rec.calls == [] and [s.path for s in out] == [Path("x.mp4"), Path("y.mp4")]
    assert not any("Starting CS2" in line for line in log)


def video(folder: Path, n: int, size: int = 10):
    (folder / str(n)).mkdir(parents=True)
    (folder / str(n) / "video.mp4").write_bytes(b"x" * size)


def test_after_a_crash_the_newest_video_may_be_cut_off(tmp_path):
    for n in (1, 2, 3):
        video(tmp_path, n)
    assert complete_segments(tmp_path, 4, crashed=True) == [1, 2]
    assert complete_segments(tmp_path, 4, crashed=False) == [1, 2, 3]


def test_empty_videos_are_never_complete(tmp_path):
    video(tmp_path, 1, size=0)
    video(tmp_path, 2)
    assert complete_segments(tmp_path, 2, crashed=False) == [2]


def test_failed_job_can_be_retried_and_keeps_its_recordings(monkeypatch):
    runs = []
    finished = threading.Event()

    def fake_run(self, job):
        runs.append(dict(job.recorded))
        job.recorded[("a", 0)] = Path("a.mp4")
        finished.set()
        if len(runs) == 1:
            raise RenderError("CS2 crashed")

    monkeypatch.setattr(jobs_mod.JobManager, "_run", fake_run)
    manager = jobs_mod.JobManager()
    job = manager.submit(demo_path="match.dem", match=SimpleNamespace(map_name="de_mirage"), steamid="1", player_name="me",
                         highlights=[hl("a")], settings=RenderSettings())
    assert finished.wait(5)
    while job.finished is None:
        time.sleep(0.01)
    assert job.status == "error" and job.to_dict()["retryable"]

    finished.clear()
    manager.retry(job.id)
    assert finished.wait(5)
    while job.finished is None:
        time.sleep(0.01)
    assert job.status == "done" and job.attempts == 2
    assert runs[1] == {("a", 0): Path("a.mp4")}
    with pytest.raises(ValueError):
        manager.retry(job.id)
