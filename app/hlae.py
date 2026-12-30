"""Records highlight segments by driving HLAE directly, without CS Demo Manager's CS2 plugin.

HLAE starts CS2 with a generated cfg that schedules everything with mirv_cmd (HLAE's
tick-based command queue): jump to each segment with demo_gototick, lock the camera on the
player, record with mirv_streams (video piped to FFmpeg plus a WAV), then quit. Each segment
ends up as <out_dir>/<n>/video.mp4 + take*/audio.wav, muxed here into <out_dir>/<n>.mp4.

A segment with a camera (utility mode: the camera follows a grenade) starts in the player's view like
any other. When the camera takes over, the game switches to its free camera and an HLAE camera path
(mirv_campath, loaded from an XML file written next to the recordings) flies it.
"""
import os
import subprocess
import time
from pathlib import Path

from .camera import CamKey
from .config import DATA_DIR, TICKRATE, find_cs2, find_cs2_patch, find_ffmpeg, find_hlae
from .render import Done, RenderedSegment, RenderError, RenderSettings, Log, fresh_dir

MIN_TICK = 96            # commands right after the demo loads can be skipped by the game
# FACEIT demos start paused; ~3 s after loading CS2 then skips back to tick 0 (before the first
# full packet) and crashes in engine2.dll. Resuming as the demo loads avoids it, and does
# nothing to demos that aren't paused. Tick 0 breaks the MIN_TICK rule on purpose: a paused
# demo never reaches MIN_TICK.
RESUME_TICK = 0
SEEK_LEAD = 2 * TICKRATE  # land this far before a segment so the scene settles after a jump
PREP_LEAD = TICKRATE      # set camera / recording target this far before recording starts
CFG_DIR = "cs2hl"        # inside game/csgo/cfg, wiped before every run
START_TIMEOUT = 180       # seconds for CS2 to appear after HLAE starts
RUN_TIMEOUT = 3 * 3600
IDLE_TIMEOUT = 45         # seconds CS2 may stay open after the last segment's video stops growing
WAV_HEADER = 44           # bytes in a WAV file with no samples
CAMERA_FOV = 90           # field of view of the grenade camera
MIN_KEYS = 4              # HLAE doesn't play a camera path with fewer keyframes
MAX_OVERLAP = 2 * TICKRATE  # a segment starting this much before the previous one ends still shares its pass
PASS_PAUSE = 5            # seconds between one pass's CS2 closing and the next one starting
CS2_CLOSE_WAIT = 120      # seconds to wait for a CS2 the user left open before giving up
LINGER_WAIT = 30          # seconds our own CS2 from the previous pass may take to close before it's killed
# Anti-cheat drivers that stop HLAE from injecting into CS2 (Windows service name -> what to call it).
ANTICHEAT_SERVICES = {"FACEIT": "the FACEIT anti-cheat", "ESEADriver2": "the ESEA anti-cheat"}
ANTICHEAT_HINT = ("Turn it off and reboot (FACEIT: Disable driver from its tray icon), then press Retry. "
                  "Turn it back on before you play.")


def _slash(p: Path) -> str:
    return str(p).replace("\\", "/")


def killfeed_filters(steamid: str, show_all: bool) -> list[str]:
    """mirv_deathmsg rules. The player's kills (and deaths) get the highlighted "local player" style;
    show_all=False hides everyone else's kills."""
    if not show_all:
        return ["mirv_deathmsg filter add block=1",
                f"mirv_deathmsg filter add attackerMatch=x{steamid} attackerIsLocal=1 block=0"]
    return [f"mirv_deathmsg filter add attackerMatch=x{steamid} attackerIsLocal=1",
            f"mirv_deathmsg filter add victimMatch=x{steamid} victimIsLocal=1"]


def overhead_names(on: bool) -> list[str]:
    """Player names over heads (2 = team pip + name). Off is set explicitly (1 = pip only) because
    the cs2-profile keeps archived cvars between runs, so a name setting would otherwise stick."""
    return [f"cl_teamid_overhead_mode {2 if on else 1}"]


def crosshair_cvars() -> list[str]:
    """Always draw a crosshair: the recorded player's own when the demo carries it
    (cl_show_observer_crosshair 2), otherwise our own, set here to a clearly visible classic static
    one. Written every run because the cs2-profile keeps cvars, and its crosshair came from Steam
    Cloud (tiny, easy to lose at 720p). -afxDisableSteamStorage keeps these from syncing back."""
    return ["crosshair 1",
            "cl_drawhud 1",
            "cl_show_observer_crosshair 2",
            "cl_crosshairstyle 4",
            "cl_crosshaircolor 1",
            "cl_crosshairalpha 255",
            "cl_crosshairsize 3",
            "cl_crosshairgap -1",
            "cl_crosshairthickness 1",
            "cl_crosshairdot 0",
            "cl_crosshair_drawoutline 1",
            "cl_crosshair_outlinethickness 1"]


def campath_xml(keys: list[CamKey]) -> str:
    """An HLAE camera path file (mirv_campath load). Times are seconds from the first keyframe: the cfg
    that loads the path lines its start up with the demo (mirv_campath offset current). HLAE needs at
    least 4 keyframes and interpolates between them itself. rx / ry / rz are roll / pitch / yaw."""
    points = "\n".join(
        f'\t\t<p t="{(k.tick - keys[0].tick) / TICKRATE:.6f}" x="{k.x}" y="{k.y}" z="{k.z}" fov="{CAMERA_FOV}" '
        f'rx="0" ry="{k.pitch}" rz="{k.yaw}"/>' for k in keys)
    return f'<?xml version="1.0" encoding="utf-8"?>\n<campath>\n\t<points>\n{points}\n\t</points>\n</campath>\n'


def camera_cfg(keys: list[CamKey], xml_path: str, late_s: float = 0.0) -> list[str]:
    """Commands that hand the view to the camera path, run on the tick of its first keyframe (or
    late_s seconds after it)."""
    k = keys[0]
    return [
        # Leave the player's view for the game's free camera, so the player model shows and no gun
        # floats in front of the lens. Since the 2026-10-14 CS2 update spec_goto only works with the demo
        # UI's own free camera off (as CS Demo Manager does).
        "cl_demo_freecam 0",
        f"spec_goto {k.x} {k.y} {k.z} {k.pitch} {k.yaw}",
        "mirv_campath clear",
        f'mirv_campath load "{xml_path}"',
        # the path's first keyframe is now (or was late_s ago)
        "mirv_campath offset current" + (f"-{late_s:.4f}" if late_s > 0 else ""),
        "mirv_campath enabled 1",
    ]


def plan_passes(segs: list[tuple]) -> list[list[tuple]]:
    """Splits segments (tuples starting with start_tick, end_tick) into passes that each play the demo
    forward only. Seeking back is very slow, so a segment that replays a moment already recorded (e.g.
    a death seen again from the killer's view) goes into another pass, i.e. another CS2 run. A small
    overlap (MAX_OVERLAP) stays in the pass; build_cfgs starts that segment a little late instead. That
    is only allowed between segments from the same point of view (the third tuple item, if any): the
    start of a victim's view, say, isn't shown anywhere else. It's never allowed for a segment with a
    camera (the last tuple item, a list of CamKey): started late, it could miss its own throw."""
    pov = lambda s: s[2] if len(s) > 2 else ""  # noqa: E731
    has_camera = lambda s: isinstance(s[-1], list)  # noqa: E731
    passes: list[list[tuple]] = []
    for seg in sorted(segs, key=lambda s: s[:2]):
        start = seg[0]
        fit = next((p for p in passes if start > p[-1][0] and start >= p[-1][1] - (
            MAX_OVERLAP if pov(p[-1]) == pov(seg) and not has_camera(seg) else 0)), None)
        if fit is None:
            passes.append([seg])
        else:
            fit.append(seg)
    return passes


def build_cfgs(demo_path, steamid: str, player_name: str, segments: list[tuple],
               out_dir: Path, settings: RenderSettings) -> dict[str, str]:
    """File name -> contents: the cfgs, plus a cam<n>.xml camera path for each segment with a camera
    (the caller writes those into out_dir). Segments are (start_tick, end_tick[, pov_name[, camera]]),
    sorted and not overlapping (see plan_passes). pov_name is whose view to record; "" = player_name.
    camera is a list of CamKey that takes over the view from its first keyframe on, or None."""
    name = player_name.replace('"', "")
    setup = [
        "sv_cheats 1",
        "volume 1",
        "demo_ui_mode 0",
        "cl_demo_predict 0",
        "cl_draw_only_deathnotices 0",  # keep the full HUD
        "cl_hud_telemetry_frametime_show 0",
        "cl_hud_telemetry_net_misdelivery_show 0",
        "cl_hud_telemetry_ping_show 0",
        "cl_hud_telemetry_serverrecvmargin_graph_show 0",
        "cl_trueview_show_status 0",
        "r_show_build_info 0",
        f"spec_show_xray {int(settings.xray)}",
        *overhead_names(settings.names),
        *crosshair_cvars(),
        "mirv_deathmsg lifetime 5",
        "mirv_deathmsg filter clear",
        *killfeed_filters(steamid, settings.killfeed_all),
        "mirv_streams record screen enabled 1",
        "mirv_streams record startMovieWav 1",
        f"mirv_streams record fps {settings.framerate}",
    ]
    files = {"setup.cfg": setup}
    schedule = [(RESUME_TICK, "demo_resume"), (MIN_TICK, f"exec {CFG_DIR}/setup")]
    pos = MIN_TICK
    cameras = any(len(s) > 3 and s[3] for s in segments)
    for n, (start, end, *rest) in enumerate(segments, 1):
        pov = (rest[0] if rest else "").replace('"', "") or name
        camera = rest[1] if len(rest) > 1 else None
        target = start - SEEK_LEAD
        if target > pos + TICKRATE:  # only jump forward, and only when it saves time
            schedule.append((pos + 1, f"demo_gototick {target}"))
            pos = target
        prep = max(start - PREP_LEAD, pos + 2)
        start = max(start, prep + 2)
        end = max(end, start + 1)
        seg_dir = _slash(out_dir / str(n))
        files[f"prep{n}.cfg"] = [
            "demo_ui_mode 0",  # keep the playback bar out of the recording
            *(["mirv_campath enabled 0"] if cameras else []),  # the camera of the segment before
            "spec_mode 1",  # first person; must come before spec_player
            f'spec_player "{pov}"',
            "mirv_deathmsg clear",
            f'mirv_streams record name "{seg_dir}"',
            f'mirv_streams settings add ffmpeg cs2hl{n} "-c:v libx264 -pix_fmt yuv420p -crf {settings.crf} '
            f'{{QUOTE}}{seg_dir}/video.mp4{{QUOTE}}"',
            f"mirv_streams record screen settings cs2hl{n}",
        ]
        schedule += [(prep, f"exec {CFG_DIR}/prep{n}"),
                     (start, "mirv_streams record start")]
        if camera and len(camera) >= MIN_KEYS and camera[0].tick < end:
            at = max(camera[0].tick, start + 1)
            files[f"cam{n}.xml"] = [campath_xml(camera).rstrip("\n")]
            files[f"cam{n}.cfg"] = camera_cfg(camera, _slash(out_dir / f"cam{n}.xml"),
                                              (at - camera[0].tick) / TICKRATE)
            schedule.append((at, f"exec {CFG_DIR}/cam{n}"))
            end = max(end, at + 1)
        schedule.append((end, "mirv_streams record end"))
        pos = end
    schedule.append((pos + TICKRATE // 2, "quit"))

    files["init.cfg"] = ["mirv_cmd clear",
                         *(f'mirv_cmd addAtTick {t} "{c}"' for t, c in schedule),
                         "tv_listen_voice_indices -1",  # before playdemo: hear every player's mic
                         "tv_listen_voice_indices_h -1",
                         "demo_ui_mode 0",  # before playdemo, or the playback bar stays up
                         f'playdemo "{_slash(Path(demo_path))}"']
    return {k: "\n".join(v) + "\n" for k, v in files.items()}


def _running(image: str) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH", "/FO", "CSV"],
                         capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return f'"{image.lower()}"' in out.lower()


def _wait_closed(image: str, timeout: float) -> bool:
    t0 = time.time()
    while _running(image):
        if time.time() - t0 > timeout:
            return False
        time.sleep(2)
    return True


def anticheat_running() -> list[str]:
    """Names of the anti-cheat drivers in ANTICHEAT_SERVICES that are running now."""
    out = []
    for service, name in ANTICHEAT_SERVICES.items():
        res = subprocess.run(["sc", "query", service], capture_output=True, text=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        if "RUNNING" in res.stdout:
            out.append(name)
    return out


def _kill(image: str) -> None:
    subprocess.run(["taskkill", "/IM", image, "/F"], capture_output=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def _ensure_ffmpeg_ini(hlae: Path) -> None:
    """HLAE pipes frames to the FFmpeg named in <hlae>/ffmpeg/ffmpeg.ini."""
    ini = hlae.parent / "ffmpeg" / "ffmpeg.ini"
    if ini.is_file():
        for line in ini.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("path=") and Path(line[5:].strip()).is_file():
                return
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RenderError("FFmpeg not found (HLAE needs it to encode video).")
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_text(f"[Ffmpeg]\nPath={ffmpeg}\n", encoding="utf-8")


def _best_take(seg_dir: Path) -> Path | None:
    """The take with the recording's audio. HLAE can leave extra header-only takes (44 bytes, no
    samples) when the demo ends, and muxing one of those produces a file with no streams."""
    takes = [w for w in seg_dir.glob("take*/audio.wav") if w.stat().st_size > WAV_HEADER]
    return max(takes, key=lambda w: w.stat().st_size, default=None)


def _mux(video: Path, wav: Path | None, out: Path, log: Log) -> Path:
    if wav is None:
        return video
    cmd = [find_ffmpeg(), "-y", "-v", "error", "-i", str(video), "-i", str(wav),
           "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out)]
    proc = subprocess.run(cmd, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode != 0:
        log(f"Could not add audio to {video.parent.name} ({proc.stderr.strip()}); using video only.")
        return video
    return out


def render_hlae(demo_path, steamid, player_name, highlights, out_dir: Path,
                settings: RenderSettings, log: Log, done: Done | None = None) -> list[RenderedSegment]:
    """Records the segments of highlights that aren't in done yet, adding each one to done as soon as
    it's known to be complete, so a failed run keeps what it recorded (see render.render)."""
    done = {} if done is None else done
    hlae, cs2 = find_hlae(), find_cs2()
    if not hlae:
        raise RenderError("HLAE.exe not found. Install HLAE (e.g. from CS Demo Manager's settings) or set HLAE_PATH.")
    if not cs2:
        raise RenderError("cs2.exe not found. Set CS2_PATH to ...\\game\\bin\\win64\\cs2.exe.")
    if _running("cs2.exe"):
        log(f"CS2 is open. Close it and recording starts by itself (waiting up to {CS2_CLOSE_WAIT} s)…")
        if not _wait_closed("cs2.exe", CS2_CLOSE_WAIT):
            raise RenderError("CS2 is already running. Close it and press Retry.")
    if not _running("steam.exe"):
        raise RenderError("Steam isn't running. Start Steam (signed in), then try again.")
    from .hlae_update import support_warning
    if warning := support_warning(hlae, find_cs2_patch()):
        log("Warning: " + warning + " (Update HLAE is in the sidebar.)")
    if anticheat := anticheat_running():
        log(f"Warning: {' and '.join(anticheat)} is running and usually stops HLAE from starting CS2.")
    hlae, cs2 = Path(hlae), Path(cs2)
    _ensure_ffmpeg_ini(hlae)

    segs = [(s.start_tick, s.end_tick, s.pov_name, h.id, i, s.camera)
            for h in highlights for i, s in enumerate(h.segments) if (h.id, i) not in done]
    passes = plan_passes(segs)
    cfg_dir = cs2.parents[2] / "csgo" / "cfg" / CFG_DIR
    out = []
    for n, pass_segs in enumerate(passes, 1):
        if len(passes) > 1:
            if n > 1:
                time.sleep(PASS_PAUSE)  # let the previous CS2 finish shutting down
            log(f"Pass {n}/{len(passes)}: " + ("each moment once." if n == 1 else
                                              "moments that overlap ones already recorded (another "
                                              "player's view, or a grenade thrown while one was in the air)."))
        out += _record_pass(hlae, cs2, cfg_dir, demo_path, steamid, player_name, pass_segs,
                            fresh_dir(out_dir, "pass"), settings, log, done)
    for f in cfg_dir.glob("*.cfg"):
        f.unlink()
    return out


def complete_segments(out_dir: Path, count: int, crashed: bool) -> list[int]:
    """Which of segments 1..count (recorded in order into out_dir/<n>/video.mp4) are complete. After a
    crash the newest video may have been cut off mid-recording, so a segment only counts once the next
    one has started; otherwise every non-empty video does."""
    def ok(n: int) -> bool:
        video = out_dir / str(n) / "video.mp4"
        return video.is_file() and video.stat().st_size > 0
    return [n for n in range(1, count + 1)
            if ok(n) and (not crashed or (out_dir / str(n + 1) / "video.mp4").exists())]


def _record_pass(hlae: Path, cs2: Path, cfg_dir: Path, demo_path, steamid, player_name, segs: list[tuple],
                 out_dir: Path, settings: RenderSettings, log: Log, done: Done) -> list[RenderedSegment]:
    """One CS2 run that records segs (start, end, pov_name, highlight id, segment index, camera) in order."""
    if not _wait_closed("cs2.exe", LINGER_WAIT):  # still shutting down after the previous pass
        _kill("cs2.exe")
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    for old in cfg_dir.glob("*.cfg"):
        old.unlink()
    for fname, text in build_cfgs(demo_path, steamid, player_name, [(s, e, pov, cam) for s, e, pov, _, _, cam in segs],
                                  out_dir, settings).items():
        # camera paths go next to the recordings: their cfg loads them by full path
        ((out_dir if fname.endswith(".xml") else cfg_dir) / fname).write_text(text, encoding="utf-8")

    dumps_before = set(cs2.parent.glob("*.mdmp"))
    cmdline = f"-insecure -novid -width {settings.width} -height {settings.height} -sw +exec {CFG_DIR}/init"
    cmd = (f'"{hlae}" -noGui -autoStart -noConfig -afxDisableSteamStorage -customLoader '
           f'-hookDllPath "{hlae.parent / "x64" / "AfxHookSource2.dll"}" -programPath "{cs2}" -cmdLine "{cmdline}"')
    # A separate CS2 profile folder keeps the HUD tweaks out of the user's own settings.
    env = {**os.environ, "USRLOCALCSGO": str(DATA_DIR / "cs2-profile")}
    log(f"Recording {len(segs)} segment(s) with HLAE (without CS Demo Manager)…")
    log("$ " + cmd)
    subprocess.Popen(cmd, env=env)

    t0 = time.time()
    while not _running("cs2.exe"):
        if time.time() - t0 > START_TIMEOUT:
            _kill("HLAE.exe")
            if anticheat := anticheat_running():
                raise RenderError(f"CS2 didn't start: {' and '.join(anticheat)} is running and blocks HLAE. "
                                  + ANTICHEAT_HINT)
            raise RenderError("CS2 didn't start. If HLAE showed an error, close anti-cheat software "
                              "(e.g. disable the FACEIT driver and reboot) and try again.", retryable=True)
        time.sleep(2)
    log("CS2 started. It jumps to each segment and records it; don't use the game window.")

    seen = set()
    last_video = out_dir / str(len(segs)) / "video.mp4"
    last_size, idle_since = -1, time.time()
    while _running("cs2.exe"):
        if time.time() - t0 > RUN_TIMEOUT:
            _kill("cs2.exe")
            _kill("HLAE.exe")
            raise RenderError("Recording took too long and was stopped.")
        for n in range(1, len(segs) + 1):
            if n not in seen and (out_dir / str(n) / "video.mp4").exists():
                seen.add(n)
                log(f"Recording segment {n}/{len(segs)}…")
        # If the demo ends before the scheduled quit, CS2 sits in its menu. Close it once the last
        # segment's video has stopped growing.
        if last_video.exists():
            size = last_video.stat().st_size
            if size != last_size:
                last_size, idle_since = size, time.time()
            elif time.time() - idle_since > IDLE_TIMEOUT:
                log("The last segment is done but CS2 is still open (the demo may have ended early); closing it.")
                _kill("cs2.exe")
                break
        time.sleep(2)
    _kill("HLAE.exe")
    log("CS2 closed.")

    crashed = set(cs2.parent.glob("*.mdmp")) - dumps_before
    complete = complete_segments(out_dir, len(segs), bool(crashed))
    out = []
    for n in complete:  # kept even if this pass failed, so a retry only records the rest
        hid, i = segs[n - 1][3:5]
        done[(hid, i)] = _mux(out_dir / str(n) / "video.mp4", _best_take(out_dir / str(n)), out_dir / f"{n}.mp4", log)
        out.append(RenderedSegment(hid, i, done[(hid, i)]))
    if len(complete) < len(segs):
        if complete:
            log(f"Kept {len(complete)} of {len(segs)} segment(s) recorded before the failure.")
        if crashed:
            raise RenderError(f"CS2 crashed during recording (crash dump: {next(iter(crashed)).name}). "
                              "If it keeps crashing, try another demo: if that works, CS2 can't play this one. "
                              "If every demo crashes, a CS2 update may have broken HLAE: use Update HLAE in "
                              "the sidebar.", retryable=True)
        n = next(n for n in range(1, len(segs) + 1) if n not in complete)
        raise RenderError(f"Segment {n} wasn't recorded ({out_dir / str(n) / 'video.mp4'} is missing). "
                          "CS2 may have closed early.", retryable=True)
    return out
