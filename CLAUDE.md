# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Windows-only local web app that turns a CS2 `.dem` into a highlight video of one player. It
finds and scores their best rounds, has CS2 itself record them from that player's view (HLAE),
then FFmpeg joins the clips with a title card, labels and crossfades. A demo contains no video,
so every render launches the real game. The user-facing setup and troubleshooting docs are in
`README.md`.

## Commands

```
run.bat                                                         # creates .venv on first run, serves http://127.0.0.1:8765
.venv\Scripts\python -m pytest tests                            # all tests
.venv\Scripts\python -m pytest tests/test_hlae.py::test_paused_demo_is_resumed_as_it_loads   # one test
.venv\Scripts\python -m app.highlights "C:\path\match.dem"                 # list players
.venv\Scripts\python -m app.highlights "C:\path\match.dem" --player NAME   # list highlights
.venv\Scripts\python scripts\probe_demo.py "C:\path\match.dem"             # dump raw demoparser2 output
```

There is no linter or build step. uvicorn runs without `--reload`, and parsed matches and jobs
live only in memory, so restart the server to pick up code changes. A restart drops the job list.

## Pipeline

`parser.py` → `highlights.py` (+ `camera.py`) → `render.py` / `hlae.py` → `compile.py`. `jobs.py` runs it, and
`main.py` exposes it over HTTP.

- **parser.py**: demoparser2 → `MatchData` (players, rounds with per-round alive rosters,
  deaths). Rounds count from the *last* match-start event, because FACEIT/ESEA demos have knife
  rounds and warmup first. `find_knife_round` picks the knife round out of what comes before (the last
  finished non-warmup round with only knife kills) into `MatchData.knife_round` / `knife_deaths`. They
  stay out of `rounds` / `deaths` so that the score, K–D and round numbers don't change; its number is
  `KNIFE_ROUND` (0, so highlight id `r0`), and only the `best` and `knife` modes use it.
- **highlights.py**: pure functions, no I/O, which the tests exercise directly by building
  `Round`/`Death` objects by hand. The scoring constants at the top are the tuning knobs. Each
  selected round becomes one uncut `Segment` (pre-roll before the first kill → post-roll after
  the last kill, or on to death / round end + MVP music, depending on the per-round options).
  Ticks are 64/s (`config.TICKRATE`). `detect_highlights(mode=…)` picks the recording mode
  (`MODES`): `best` (scored rounds), `knife` (one clip per round with knife kills), `deaths` (each
  death as two segments: the player's view, then the killer's via `Segment.pov`) and `misses`
  (missed shots with the picked guns, from `MatchData.shots`, which holds every gun shot). A hit
  is any `player_hurt` by the shooter within `parser.HIT_WINDOW` ticks. Shots from one gun less
  than `BURST_GAP_S` apart form a burst, and a burst is one miss only if none of its shots hit, so
  a whiffed spray counts once. `miss_weapons` feeds the gun picker, and `title_for` names the title
  card ("AWP MISSES" when one gun is picked).
- **render.py**: picks the recording mode from `CS2HL_RENDER_MODE`. The default is `hlae`
  (in `hlae.py`). `config` and `per-clip` are older fallbacks that call CS Demo Manager's
  `csdm video`. Note that csdm exits 0 even when CS2 crashed, so its output is also checked for
  "Game error".
- **compile.py**: FFmpeg normalizes each clip, burns in labels, makes the title card, and
  crossfades everything into `data/output/<map>_<player>_<job>.mp4`. The "who's talking" boxes
  are drawn here too, not by the game HUD: `parser.parse_voice_ticks` reads the demo's voice
  packets (demoparser2 `parse_voice`, one per 20 ms of speech), and `voice.py` turns them into
  per-segment talk times. Voice is only parsed for jobs with that option on.
- **Opening hook**: each `Highlight` has a `moment_tick` (best kill by `kill_points`, ties to the
  later kill; first missed shot; the death). `pick_hook` chooses the clip (the UI's ⚡ override or
  the top score), `hook_window` turns the moment into times inside that clip's segment-0 recording,
  and `compile.make_hook` cuts it from the already-recorded clip: normal speed, then `HOOK_SPEED`
  slow motion (`minterpolate`, audio pitched down with `asetrate`) and a white flash on the kill.
  No extra CS2 pass. A failed hook is logged and the video goes on without it.
- **Victim's view** (`add_victim_views`, best/knife modes, on by default): after each kill the clip
  cuts to the victim's view of their death, then back. The player's view stays one recording
  (segment 0, which the hook uses). Victims' views are extra segments (`Segment.view == "victim"`),
  and `Highlight.pieces` says how to cut them together; `compile.make_clip` trims the pieces with `-ss/-t`.
  Kills within `VICTIM_GROUP_S` of each other are shown first, then each victim's view, with no
  overlaps. The views replay moments that were already recorded, so they cost a second CS2 pass.
  `plan_passes` only allows the small `MAX_OVERLAP` between segments from the same point of view.
- **Utility mode** (`detect_utility`): one clip per grenade the player threw, with the result in the
  label (`throw_result`: enemies blinded, damage, "wasted"). `parser.parse_throws` reads the throws
  (demoparser2 `parse_grenades` gives each projectile's position on every tick; entity ids are reused,
  so `_flights` splits them). It costs a few seconds, so `main._match(throws=True)` only runs it when
  this mode is asked for (`MatchData.throws` is `None` until then). `weapons` carries the picked kinds.
  The clip is one segment: the player's view until the grenade leaves the hand, then `Segment.camera`
  (`camera.follow_camera`, keyframes) takes over. With no map geometry, the camera trails the grenade
  along the grenade's own path (known to be free of walls), then backs off along it to watch the
  result, staying where the path suggests a clear line of sight. Turn speed and pitch are capped.
  Throws while another grenade is in the air make overlapping segments, which `plan_passes` puts in
  separate passes. No hook (`moment_tick` is `None`). The csdm render modes ignore the camera.
- X-ray and names over heads are plain cvars in `setup.cfg` (`spec_show_xray`,
  `cl_teamid_overhead_mode`), written explicitly even when off because the cs2-profile keeps cvars.
  The crosshair is too (`hlae.crosshair_cvars`): the player's own via `cl_show_observer_crosshair 2`,
  else a visible static fallback, since the profile's Steam Cloud crosshair is tiny.
- **jobs.py**: two worker threads, each with a queue. The record worker runs CS2 one job at a time,
  because only one CS2 instance can run at a time. It then hands the job (status `recorded`, with
  `Job.segments`) to the compile worker, so the next job records while FFmpeg joins the previous
  one. A Retry of a job that failed while compiling goes straight back to the compile queue.
  Exceptions become `job.error`, and the traceback goes into the job log shown in the UI.
- **main.py**: FastAPI plus the static frontend. Demos registered by path or upload are stored in
  `data/demos/index.json` and keyed by a random id.
  - A background thread caches each demo's `parser.demo_summary` there (map, final score, source;
    about 1 s per demo, versus several seconds for `parse_demo`).
  - Archives (`archive.py`): a demo can be given as FACEIT's `.dem.zst`, or `.dem.gz` / `.dem.bz2`, by
    upload or by path. Either way it's unpacked into `DEMOS_DIR` and the archive isn't touched. An
    archive added by path is remembered in the index (`archive`), so adding it again gives the same
    demo. zstd needs the `zstandard` package; its stream reader doesn't report a cut-off file, so
    `_zst_chunks` checks that the last frame ended.
  - `DELETE /api/demos/{id}` deletes the file only for the app's own copies (uploaded or unpacked),
    which live in `DEMOS_DIR`.
  - `/api/videos` lists `data/output/*.mp4` from disk, so finished videos outlive the in-memory
    job list. Jobs write a `.json` sidecar with player/map/mode, and older files are described
    from their names. `DELETE /api/videos/{name}` removes a video and its sidecar.
  - Storage page (`storage.py` has the file work): `/api/storage` sizes `data/renders`, the videos
    and the uploaded demos. A job's working files (`data/renders/<job id>`: raw recordings, compile
    pieces) are never deleted automatically. `POST /api/storage/clean` deletes them for finished
    renders and for folders no job in memory owns. It keeps running jobs' files, and failed jobs'
    too, because a Retry reuses the recordings. `DELETE /api/storage/renders/{id}` also takes a
    failed job's, and `JobManager.forget_recordings` then makes its Retry record everything again.
  - Everything under `data/` is gitignored runtime state.
- **app/static**: plain JS, no build step. `app.js` has a hash router (`#/demos`,
  `#/demo/<id>/<steamid>/<mode>`, `#/videos`, `#/storage`) and one render function per view, with events
  delegated on `#view`. Settings and recent demos are kept in `localStorage`.

## HLAE recording mode (`hlae.py`): the fragile part

`build_cfgs` writes cfgs to `<CS2>/game/csgo/cfg/cs2hl/`, and HLAE launches CS2 with
`+exec cs2hl/init`. `init.cfg` queues every action with `mirv_cmd addAtTick`, then calls
`playdemo`. Rules that were learned the hard way:

- **`demo_resume` at tick 0 (`RESUME_TICK`)**: FACEIT demos start paused. About 3 s in, CS2
  skips back to tick 0 and crashes in `engine2.dll`. Resuming as the demo loads prevents this.
  Every other command waits until `MIN_TICK` (96), because commands right after load can be
  dropped.
- **Forward-only jumps**: the demo only ever jumps forward with `demo_gototick`. A jump is
  skipped when the next segment is within about 1 s. Seeking backwards replays from the start
  and is very slow. Segments that overlap (a `deaths`-mode death replayed from the killer's view,
  `Segment.pov`) are split by `plan_passes` into separate CS2 runs, each forward-only.
- **Grenade camera** (utility mode, segments with `Segment.camera`): on the tick of the camera's
  first keyframe `camN.cfg` runs `cl_demo_freecam 0` + `spec_goto` (the free camera: in first person
  the player model is hidden and the gun would float in front of the lens; `spec_goto` needs the demo
  UI's free camera off since the 2026-10-14 CS2 update), then loads `camN.xml` with `mirv_campath load`,
  lines it up with `mirv_campath offset current` (path times are seconds from its first keyframe; HLAE
  plays paths on game time, not ticks) and enables it. The XML is written next to the recordings and
  holds `rx`/`ry`/`rz` = roll/pitch/yaw. Every `prepN.cfg` of such a pass turns the path off again and
  goes back to `spec_mode 1`. This was written from HLAE's and CS Demo Manager's source and has not
  been through a real render yet: check timing (camera vs grenade) and the HUD on the first one.
- **Quoted arguments go in a cfg**: `mirv_cmd` can't hold nested quotes, so commands with quoted
  arguments (player name, output paths) go in `prepN.cfg`, which is exec'd at the right tick.
- **`demo_ui_mode 0` before `playdemo`**: otherwise the playback bar ends up in the recording.
  The same goes for `tv_listen_voice_indices -1` (player voices).
- **Separate CS2 profile**: `USRLOCALCSGO=data/cs2-profile` keeps the HUD tweaks out of the
  user's real CS2 settings.
- **Crash detection**: a missing `video.mp4` plus a new `*.mdmp` in `game/bin/win64/` means CS2
  crashed. Each segment's video and `take*/audio.wav` are muxed into `raw/<n>.mp4`.
- **Retries**: `RenderError(retryable=True)` (crash, CS2 didn't start, segment missing, csdm "Game
  error") makes `render.render` try again `AUTO_RETRIES` times (`CS2HL_RETRIES`). The `done` dict
  ((highlight id, segment index) → file, kept on `Job.recorded`) is filled as segments finish, so a
  retry records only the rest; after a crash a segment counts only once the next one has started
  (`complete_segments`). Each attempt writes to a fresh `passN` / `tryN` folder. Missing tools,
  Steam not running, a CS2 the user left open, or a running anti-cheat driver (`ANTICHEAT_SERVICES`,
  checked with `sc query`) are not retryable. `POST /api/jobs/{id}/retry` re-queues a failed job
  with its recordings (the UI's Retry button).

Changes here can only be verified by a real render: it needs Steam running, CS2 not running,
and anti-cheat that blocks HLAE (e.g. the FACEIT driver) turned off. The unit tests only check
the generated cfg text. `CRASHING_DEMOS` in `render.py` maps an installed CS2 version to demo
versions that crash even without this app, and the UI warns about those pairs. The installed
version comes from `steam.inf`; a demo's version is
`DemoParser(path).parse_header()["patch_version"]`.

## Testing without CS2

`scripts\fake_csdm.bat` stands in for `csdm.exe` and writes test-pattern clips, so the
compile/UI path can run without the game. Set `CSDM_PATH=%CD%\scripts\fake_csdm.bat` and
`CS2HL_RENDER_MODE=config` (or `per-clip`); the default `hlae` mode never calls csdm.

## Environment overrides

Tool paths are resolved in `config.py`: `CSDM_PATH`, `HLAE_PATH` (default:
`~/.csdm/hlae/HLAE.exe`, CS Demo Manager's copy), `CS2_PATH` (otherwise found through the Steam
registry and library folders), `FFMPEG_PATH`, `FFPROBE_PATH`, `CS2HL_FONT`, and `CS2HL_DATA`
(the data directory).
