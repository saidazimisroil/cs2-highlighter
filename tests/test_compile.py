import subprocess

import pytest

from app.compile import HOOK_SPEED, TITLE_S, ClipSpec, HookSpec, Talker, join, make_clip, make_hook, make_title, probe
from app.config import find_ffmpeg, find_ffprobe

pytestmark = pytest.mark.skipif(not (find_ffmpeg() and find_ffprobe()), reason="needs FFmpeg")


def clip(path, seconds=1.5):
    subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=d={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(path)], check=True)
    return path


def test_joined_video_plays_in_browsers(tmp_path):
    # xfade made libx264 write yuv444p (High 4:4:4), which Chrome shows as a blank 0:00 player.
    out = tmp_path / "out.mp4"
    join([clip(tmp_path / "a.mp4"), clip(tmp_path / "b.mp4")], out, 23, lambda _: None)
    pix_fmt = subprocess.run([find_ffprobe(), "-v", "error", "-select_streams", "v", "-show_entries",
                              "stream=pix_fmt", "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout
    assert pix_fmt.strip() == "yuv420p"


def test_clip_with_talkers_renders(tmp_path):
    # names with characters that FFmpeg filters treat specially still go through (textfile)
    talkers = [Talker("Kil'ler: 1", 2, [(0.1, 0.6), (1.0, 1.4)]), Talker("ct guy", 3, [(0.3, 1.2)])]
    spec = ClipSpec("Round 1 · 3 kills", [clip(tmp_path / "a.mp4")], [""], [talkers])
    out = tmp_path / "out.mp4"
    make_clip(spec, out, tmp_path, "label01", 320, 180, 30, lambda _: None)
    assert probe(out)[0] > 1


def test_hook_plays_normal_then_slow_with_sound(tmp_path):
    src = clip(tmp_path / "a.mp4", seconds=3)
    out = tmp_path / "hook.mp4"
    make_hook(HookSpec(src, 0.5, 1.2, 1.6, 1.4), out, 320, 180, 30, lambda _: None)
    duration, has_audio = probe(out)
    assert abs(duration - (0.7 + 0.4 / HOOK_SPEED)) < 0.15 and has_audio


def test_hook_that_starts_in_slow_motion(tmp_path):
    # the clip starts right at the slow part (a short "before the moment" setting)
    src = clip(tmp_path / "a.mp4", seconds=2)
    out = tmp_path / "hook.mp4"
    make_hook(HookSpec(src, 0, 0, 0.5, 0.3), out, 320, 180, 30, lambda _: None)
    assert abs(probe(out)[0] - 0.5 / HOOK_SPEED) < 0.15


def test_title_card_is_short(tmp_path):
    out = tmp_path / "title.mp4"
    make_title(out, tmp_path, "player", "de_test · 13–7", 320, 180, 30, lambda _: None)
    assert abs(probe(out)[0] - TITLE_S) < 0.1


def test_clip_plays_pieces_of_its_recordings_in_order(tmp_path):
    # own view cut at 1 s, the victim's view, then the rest of the own view
    own, victim = clip(tmp_path / "own.mp4", 2.0), clip(tmp_path / "victim.mp4", 1.0)
    talkers = [Talker("caller", 3, [(0.5, 1.8)])]
    spec = ClipSpec("Round 1", [own, victim], ["", "VICTIM'S VIEW · e1"], [talkers, []],
                    [(0, 0.0, 1.0), (1, 0.0, 1.0), (0, 1.0, 2.0)])
    out = tmp_path / "out.mp4"
    make_clip(spec, out, tmp_path, "label01", 320, 180, 30, lambda _: None)
    assert abs(probe(out)[0] - 3.0) < 0.2
