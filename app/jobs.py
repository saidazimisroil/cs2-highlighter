"""Background workers for render jobs. One records in CS2 (only one CS2 can run at a time), the other
puts recorded clips together with FFmpeg, so the next job's recording starts while the last one compiles."""
import json
import queue
import re
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .compile import ClipSpec, HookSpec, Talker, compile_video
from .config import OUTPUT_DIR, RENDERS_DIR, TICKRATE
from .highlights import Highlight, Segment, hook_window, title_for
from .parser import MatchData, parse_voice_ticks
from .render import RenderedSegment, RenderSettings, render
from .voice import talk_spans, talkers_in

MAX_LOG = 3000


@dataclass
class Job:
    id: str
    demo_path: str
    match: MatchData
    steamid: str
    player_name: str
    highlights: list[Highlight]
    settings: RenderSettings
    mode: str = "best"  # highlights.MODES
    # misses mode: the guns picked; utility mode: the kinds of grenade picked (empty = all)
    weapons: list[str] = field(default_factory=list)
    hook_id: str = ""  # the highlight whose moment opens the video in slow motion; "" = no hook
    status: str = "queued"  # queued | recording | recorded (waits to compile) | compiling | done | error
    log: list[str] = field(default_factory=list)
    output: str | None = None
    error: str | None = None
    created: float = field(default_factory=time.time)
    finished: float | None = None
    attempts: int = 0  # runs of this job: 1, plus one per Retry
    # segments recorded so far, (highlight id, segment index) -> file; a Retry records only the rest
    recorded: dict[tuple[str, int], Path] = field(default_factory=dict)
    segments: list[RenderedSegment] | None = None  # every segment, once recording has finished

    def add_log(self, line: str) -> None:
        self.log.append(line)
        if len(self.log) > MAX_LOG:
            del self.log[: len(self.log) - MAX_LOG]

    def to_dict(self, log_tail: int = 400) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "player": self.player_name,
            "map": self.match.map_name,
            "mode": self.mode,
            "clips": [h.label for h in self.highlights],
            "segments": sum(len(h.segments) for h in self.highlights),
            "log": self.log[-log_tail:],
            "output": self.output,
            "error": self.error,
            "created": self.created,
            "finished": self.finished,
            "attempts": self.attempts,
            "retryable": self.status == "error",
        }


def _caption(seg: Segment) -> str:
    if seg.view == "victim":
        return f"VICTIM'S VIEW · {seg.pov_name}"
    return f"KILLER'S VIEW · {seg.pov_name}" if seg.pov else ""


def _pieces(h: Highlight) -> list[tuple[int, float, float]]:
    """h.pieces as (segment index, from_s, to_s) within each segment's recording."""
    out = []
    for p in h.pieces:
        start = h.segments[p.segment].start_tick
        out.append((p.segment, (p.start_tick - start) / TICKRATE, (p.end_tick - start) / TICKRATE))
    return out


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "player"


class JobManager:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self._record_queue: queue.Queue[Job] = queue.Queue()
        self._compile_queue: queue.Queue[Job] = queue.Queue()
        threading.Thread(target=self._record_worker, daemon=True).start()
        threading.Thread(target=self._compile_worker, daemon=True).start()

    def submit(self, **kwargs) -> Job:
        job = Job(id=uuid.uuid4().hex[:10], attempts=1, **kwargs)
        self.jobs[job.id] = job
        self._record_queue.put(job)
        return job

    def retry(self, job_id: str) -> Job:
        """Runs a failed job again. Segments it already recorded are kept, so CS2 only records the rest
        (and a job that failed while compiling goes straight back to compiling)."""
        job = self.jobs[job_id]
        if job.status != "error":
            raise ValueError("Only a failed render can be retried.")
        job.error, job.finished = None, None
        job.attempts += 1
        job.add_log("")
        if job.segments is not None:
            job.status = "recorded"
            job.add_log("—— Retry: everything is recorded, putting the video together again ——")
            self._compile_queue.put(job)
        else:
            job.status = "queued"
            job.add_log(f"—— Retry ({len(job.recorded)} segment(s) already recorded) ——")
            self._record_queue.put(job)
        return job

    def forget_recordings(self, job_id: str) -> None:
        """For a failed job whose recording files are being deleted (Storage page): a Retry then records
        everything again instead of looking for the files."""
        job = self.jobs[job_id]
        job.recorded.clear()
        job.segments = None
        job.add_log("Recording files deleted: a Retry records everything again.")

    @staticmethod
    def _fail(job: Job, e: Exception) -> None:
        job.status = "error"
        job.error = str(e)
        job.add_log("ERROR: " + str(e))
        job.add_log(traceback.format_exc())
        job.finished = time.time()

    def _record_worker(self) -> None:
        while True:
            job = self._record_queue.get()
            try:
                job.status = "recording"
                job.segments = self._record(job)
            except Exception as e:  # report every failure in the UI
                self._fail(job, e)
                continue
            job.status = "recorded"
            job.add_log("Recording finished; CS2 is free for the next video.")
            self._compile_queue.put(job)

    def _compile_worker(self) -> None:
        while True:
            job = self._compile_queue.get()
            try:
                job.status = "compiling"
                self._compile(job)
                job.status = "done"
                job.finished = time.time()
            except Exception as e:
                self._fail(job, e)

    @staticmethod
    def _record(job: Job) -> list[RenderedSegment]:
        return render(job.demo_path, job.steamid, job.player_name, job.highlights,
                      RENDERS_DIR / job.id / "raw", job.settings, job.add_log, done=job.recorded)

    def _compile(self, job: Job) -> None:
        work = RENDERS_DIR / job.id
        s = job.settings
        by_highlight: dict[str, list[Path]] = {}
        for seg in sorted(job.segments, key=lambda r: r.index):
            by_highlight.setdefault(seg.highlight_id, []).append(seg.path)
        spans = self._voice_spans(job) if s.voice else []
        clips = [ClipSpec(h.label, by_highlight[h.id], [_caption(seg) for seg in h.segments],
                          [self._talkers(job, h, seg, spans) for seg in h.segments] if spans else [],
                          _pieces(h))
                 for h in job.highlights if h.id in by_highlight]
        won, lost = job.match.score_for(job.steamid)
        suffix = "" if job.mode == "best" else f"_{job.mode}"
        out = OUTPUT_DIR / f"{job.match.map_name}_{_safe(job.player_name)}{suffix}_{job.id}.mp4"
        compile_video(job.player_name, f"{job.match.map_name} · {won}–{lost}", clips, out,
                      work / "compile", s.width, s.height, s.framerate, s.crf, job.add_log,
                      kind=title_for(job.mode, job.weapons), hook=self._hook(job, by_highlight))
        job.output = str(out)
        # what the Videos page shows for this file, also after a restart (when this Job is gone)
        out.with_suffix(".json").write_text(json.dumps({
            "player": job.player_name, "map": job.match.map_name, "mode": job.mode,
            "title": title_for(job.mode, job.weapons), "clips": [h.label for h in job.highlights],
        }), encoding="utf-8")

    @staticmethod
    def _hook(job: Job, by_highlight: dict[str, list[Path]]) -> HookSpec | None:
        """The hook comes from the recording of its highlight's first segment (the player's own view)."""
        h = next((x for x in job.highlights if x.id == job.hook_id), None)
        if h is None or h.moment_tick is None or not by_highlight.get(h.id):
            return None
        seg = h.segments[0]
        window = hook_window(seg, h.moment_tick)
        if window is None:
            job.add_log(f"No hook: the moment isn't inside the recording of {h.label}.")
            return None
        job.add_log(f"Hook: {h.label}")
        return HookSpec(by_highlight[h.id][0], *window, (h.moment_tick - seg.start_tick) / TICKRATE)

    @staticmethod
    def _voice_spans(job: Job) -> list[tuple[str, int, int]]:
        job.add_log("Reading voice chat from the demo…")
        ticks = parse_voice_ticks(job.demo_path)
        if not ticks:
            job.add_log("No voice chat in this demo; the video won't show who's talking.")
            return []
        job.add_log(f"{len(ticks)} player(s) talked on voice chat.")
        return talk_spans(ticks)

    @staticmethod
    def _talkers(job: Job, h: Highlight, seg: Segment, spans) -> list[Talker]:
        roster = job.match.roster_of(h.round)
        out = []
        for sid, times in talkers_in(spans, seg.start_tick, seg.end_tick):
            p = job.match.player(sid)
            out.append(Talker(p.name if p else sid, roster.get(sid, p.team if p else 0), times))
        return out
