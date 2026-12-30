import re
from pathlib import Path

import xml.etree.ElementTree as ET

from app.camera import CamKey
from app.config import TICKRATE as S
from app.hlae import MAX_OVERLAP, MIN_TICK, PREP_LEAD, RESUME_TICK, SEEK_LEAD, _best_take, build_cfgs, plan_passes
from app.render import RenderSettings

STEAMID = "76561199396077107"
OUT = Path(r"C:\out\raw")


def schedule(cfgs):
    """[(tick, command)] from init.cfg's mirv_cmd lines."""
    return [(int(t), c) for t, c in re.findall(r'^mirv_cmd addAtTick (\d+) "(.*)"$', cfgs["init.cfg"], re.M)]


def build(segments, name="DIAS_GEEK", demo=r"C:\demos\match.dem"):
    return build_cfgs(demo, STEAMID, name, segments, OUT, RenderSettings())


def test_jumps_to_each_segment_and_records_it():
    cfgs = build([(136828, 137724), (144413, 145309)])
    assert schedule(cfgs) == [
        (RESUME_TICK, "demo_resume"),
        (MIN_TICK, "exec cs2hl/setup"),
        (MIN_TICK + 1, f"demo_gototick {136828 - SEEK_LEAD}"),
        (136828 - PREP_LEAD, "exec cs2hl/prep1"),
        (136828, "mirv_streams record start"),
        (137724, "mirv_streams record end"),
        (137725, f"demo_gototick {144413 - SEEK_LEAD}"),
        (144413 - PREP_LEAD, "exec cs2hl/prep2"),
        (144413, "mirv_streams record start"),
        (145309, "mirv_streams record end"),
        (145309 + S // 2, "quit"),
    ]
    assert cfgs["init.cfg"].startswith("mirv_cmd clear\n")
    assert cfgs["init.cfg"].rstrip().endswith('demo_ui_mode 0\nplaydemo "C:/demos/match.dem"')
    assert cfgs["prep1.cfg"].startswith("demo_ui_mode 0\n")


def test_close_segments_play_through_instead_of_jumping():
    cfgs = build([(10000, 10500), (10500 + S // 2, 11000)])
    jumps = [c for _, c in schedule(cfgs) if c.startswith("demo_gototick")]
    assert jumps == [f"demo_gototick {10000 - SEEK_LEAD}"]


def test_segment_near_demo_start_keeps_ticks_ordered():
    ticks = [t for t, _ in schedule(build([(50, 400)]))][1:]  # after the tick-0 resume
    assert ticks == sorted(ticks) and ticks[0] == MIN_TICK
    assert all(t >= MIN_TICK for t in ticks)


def test_paused_demo_is_resumed_as_it_loads():
    # FACEIT demos start paused, and CS2 crashes when it skips back to tick 0 a few seconds in.
    assert schedule(build([(136828, 137724)]))[0] == (RESUME_TICK, "demo_resume")


def test_prep_cfg_focuses_player_and_names_outputs():
    prep = build([(5000, 6000)], name='Bad"Name').get("prep1.cfg")
    assert 'spec_player "BadName"' in prep
    assert prep.index("spec_mode 1") < prep.index("spec_player")
    assert 'mirv_streams record name "C:/out/raw/1"' in prep
    assert "{QUOTE}C:/out/raw/1/video.mp4{QUOTE}" in prep
    assert "mirv_streams record screen settings cs2hl1" in prep


def test_full_hud_is_shown():
    assert "cl_draw_only_deathnotices 0" in build([(5000, 6000)])["setup.cfg"]


def test_player_voices_are_enabled_before_the_demo_loads():
    init = build([(5000, 6000)])["init.cfg"]
    assert init.index("tv_listen_voice_indices -1") < init.index("playdemo")
    assert init.index("tv_listen_voice_indices_h -1") < init.index("playdemo")


def test_kill_feed_shows_every_kill_by_default():
    setup = build([(5000, 6000)])["setup.cfg"]
    assert "block=1" not in setup
    lines = setup.splitlines()
    assert f"mirv_deathmsg filter add attackerMatch=x{STEAMID} attackerIsLocal=1" in lines
    assert f"mirv_deathmsg filter add victimMatch=x{STEAMID} victimIsLocal=1" in lines
    assert "demo_ui_mode 0" in setup


def test_kill_feed_can_show_only_the_player():
    setup = build_cfgs(r"C:\demos\match.dem", STEAMID, "x", [(5000, 6000)], OUT,
                       RenderSettings(killfeed_all=False))["setup.cfg"]
    assert "mirv_deathmsg filter add block=1" in setup
    assert f"attackerMatch=x{STEAMID} attackerIsLocal=1 block=0" in setup
    assert "victimMatch" not in setup


def test_xray_and_names_are_off_by_default():
    lines = build([(5000, 6000)])["setup.cfg"].splitlines()
    assert "spec_show_xray 0" in lines
    assert "cl_teamid_overhead_mode 1" in lines  # set even when off: the cs2 profile keeps cvars


def test_xray_and_names_can_be_turned_on():
    lines = build_cfgs(r"C:\demos\match.dem", STEAMID, "x", [(5000, 6000)], OUT,
                       RenderSettings(xray=True, names=True))["setup.cfg"].splitlines()
    assert "spec_show_xray 1" in lines
    assert "cl_teamid_overhead_mode 2" in lines


def test_crosshair_is_always_drawn():
    # The player's own crosshair if the demo has it, else a visible fallback; set every run.
    lines = build([(5000, 6000)])["setup.cfg"].splitlines()
    assert "crosshair 1" in lines
    assert "cl_show_observer_crosshair 2" in lines
    cheats = lines.index("sv_cheats 1")
    assert all(i > cheats for i, l in enumerate(lines) if "crosshair" in l)


def test_empty_takes_left_at_demo_end_are_ignored(tmp_path):
    # HLAE wrote a header-only take0001 next to the real audio when the demo ended.
    for take, size in (("take0000", 15_000_000), ("take0001", 44)):
        (tmp_path / take).mkdir()
        (tmp_path / take / "audio.wav").write_bytes(b"\0" * size)
    assert _best_take(tmp_path) == tmp_path / "take0000" / "audio.wav"
    (tmp_path / "take0000" / "audio.wav").write_bytes(b"\0" * 44)
    assert _best_take(tmp_path) is None  # no audio at all: keep the video only


def test_replayed_moments_are_recorded_in_a_second_pass():
    segs = [(5000, 5400, "", "d5256", 0), (5000, 5400, "killer", "d5256", 1),
            (9000, 9400, "", "d9256", 0), (9000, 9400, "other", "d9256", 1)]
    passes = plan_passes(segs)
    assert [[s[2] for s in p] for p in passes] == [["", ""], ["killer", "other"]]


def test_separate_and_slightly_overlapping_segments_share_one_pass():
    segs = [(5000, 6000), (6000 - MAX_OVERLAP, 7000), (20000, 21000)]
    assert plan_passes(segs) == [segs]
    assert len(plan_passes([(5000, 8000), (6000, 9000)])) == 2  # big overlap: another pass


def test_overlap_from_another_view_needs_another_pass():
    # A victim's view that starts just before the player's view ends would start late in the same
    # pass and miss the death, so a different point of view never shares a pass when overlapping.
    segs = [(5000, 6000, ""), (6000 - MAX_OVERLAP // 2, 7000, "e1")]
    assert len(plan_passes(segs)) == 2
    assert len(plan_passes([(5000, 6000, ""), (6000, 7000, "e1")])) == 1  # touching is fine


def test_segment_records_from_its_own_point_of_view():
    cfgs = build([(5000, 6000, ""), (9000, 9500, 'Kil"ler')])
    assert 'spec_player "DIAS_GEEK"' in cfgs["prep1.cfg"]
    assert 'spec_player "Killer"' in cfgs["prep2.cfg"]


# ---- grenade camera (utility mode) -----------------------------------------------------------

def camera(first, n=40):
    """Keyframes every 4 ticks from first, flying along +x."""
    return [CamKey(first + 4 * i, 100.0 + 10 * i, -50.5, 64.0, 5.0, 90.0) for i in range(n)]


def test_camera_segment_flies_an_hlae_camera_path():
    cfgs = build([(10000, 10600, "", camera(10200))])
    assert schedule(cfgs)[-5:] == [
        (10000 - PREP_LEAD, "exec cs2hl/prep1"),
        (10000, "mirv_streams record start"),
        (10200, "exec cs2hl/cam1"),  # the player's view until the grenade is in the air
        (10600, "mirv_streams record end"),
        (10600 + S // 2, "quit"),
    ]
    assert cfgs["cam1.cfg"].splitlines() == [
        "cl_demo_freecam 0",
        "spec_goto 100.0 -50.5 64.0 5.0 90.0",  # the free camera, at the first keyframe
        "mirv_campath clear",
        'mirv_campath load "C:/out/raw/cam1.xml"',
        "mirv_campath offset current",  # the path starts now
        "mirv_campath enabled 1",
    ]
    points = ET.fromstring(cfgs["cam1.xml"].split("?>", 1)[1]).findall("./points/p")
    assert len(points) == 40
    assert points[0].attrib == {"t": "0.000000", "x": "100.0", "y": "-50.5", "z": "64.0", "fov": "90",
                                "rx": "0", "ry": "5.0", "rz": "90.0"}  # rx / ry / rz = roll / pitch / yaw
    assert float(points[16].get("t")) == 1.0  # 64 ticks later
    assert "mirv_campath enabled 0" in cfgs["prep1.cfg"].splitlines()


def test_next_segment_gets_the_players_view_back():
    cfgs = build([(10000, 10600, "", camera(10200)), (20000, 20500, "", None)])
    prep2 = cfgs["prep2.cfg"].splitlines()
    assert prep2.index("mirv_campath enabled 0") < prep2.index("spec_mode 1") < prep2.index('spec_player "DIAS_GEEK"')
    assert "cam2.cfg" not in cfgs and "cam2.xml" not in cfgs


def test_cfgs_without_a_camera_dont_mention_camera_paths():
    cfgs = build([(10000, 10600), (20000, 20500, "someone")])
    assert not any("campath" in text or "spec_goto" in text for text in cfgs.values())
    assert set(cfgs) == {"setup.cfg", "init.cfg", "prep1.cfg", "prep2.cfg"}


def test_camera_that_should_have_started_before_the_recording_catches_up():
    cfgs = build([(10000, 10600, "", camera(9990))])  # its first keyframe is 11 ticks before recording + 1
    assert (10001, "exec cs2hl/cam1") in schedule(cfgs)
    assert f"mirv_campath offset current-{11 / S:.4f}" in cfgs["cam1.cfg"].splitlines()


def test_camera_too_short_for_hlae_is_left_out():
    cfgs = build([(10000, 10600, "", camera(10200, n=3))])  # HLAE needs 4 keyframes
    assert "cam1.cfg" not in cfgs and not any("exec cs2hl/cam" in c for _, c in schedule(cfgs))


def test_camera_segments_never_share_a_pass_when_they_overlap():
    a = (10000, 10600, "", "u1", 0, camera(10200))
    b = (10600 - MAX_OVERLAP + 10, 11200, "", "u2", 0, camera(10700))  # a small overlap, same point of view
    assert plan_passes([a, b]) == [[a], [b]]  # started late, b could miss its own throw
    c = (10600, 11200, "", "u3", 0, camera(10700))
    assert plan_passes([a, c]) == [[a, c]]
    plain = (10600 - MAX_OVERLAP + 10, 11200, "", "r2", 0, None)
    assert plan_passes([a[:5] + (None,), plain]) == [[a[:5] + (None,), plain]]  # without a camera it still may
