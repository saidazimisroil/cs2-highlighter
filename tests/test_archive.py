import bz2
import gzip
import io
import os

import pytest
import zstandard

from app.archive import ArchiveError, demo_name, is_archive, save_demo

DEMO = os.urandom(200_000) + b"PBDEMS2" * 100_000  # part that doesn't compress, part that does
PACK = {".zst": zstandard.ZstdCompressor().compress, ".gz": gzip.compress, ".bz2": bz2.compress}


def test_demo_name_drops_the_archive_ending():
    assert demo_name("match.dem") == "match.dem"
    assert demo_name("1-3fe4f39f-1-1.dem.zst") == "1-3fe4f39f-1-1.dem"
    assert demo_name(r"C:\Users\me\Downloads\Match.DEM.GZ") == "Match.DEM"
    assert demo_name("match.dem.bz2") == "match.dem"
    for other in ("match.zst", "video.mp4", "match.dem.zip", "dem", ""):
        assert demo_name(other) is None
    assert is_archive("a.dem.zst") and not is_archive("a.dem")


@pytest.mark.parametrize("kind", PACK)
def test_archives_are_unpacked(tmp_path, kind):
    dest = tmp_path / "match.dem"
    save_demo(io.BytesIO(PACK[kind](DEMO)), "match.dem" + kind, dest)
    assert dest.read_bytes() == DEMO
    assert os.listdir(tmp_path) == ["match.dem"]


def test_a_plain_demo_is_copied(tmp_path):
    save_demo(io.BytesIO(DEMO), "match.dem", tmp_path / "match.dem")
    assert (tmp_path / "match.dem").read_bytes() == DEMO


def test_zst_in_several_frames(tmp_path):
    half = len(DEMO) // 2
    packed = PACK[".zst"](DEMO[:half]) + PACK[".zst"](DEMO[half:])
    save_demo(io.BytesIO(packed), "match.dem.zst", tmp_path / "match.dem")
    assert (tmp_path / "match.dem").read_bytes() == DEMO


@pytest.mark.parametrize("kind", PACK)
def test_a_cut_off_download_is_refused_and_leaves_nothing(tmp_path, kind):
    packed = PACK[kind](DEMO)
    with pytest.raises(ArchiveError, match="download it again"):
        save_demo(io.BytesIO(packed[:len(packed) // 2]), "match.dem" + kind, tmp_path / "match.dem")
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("kind", PACK)
def test_a_file_that_isnt_an_archive_is_refused(tmp_path, kind):
    for junk in (b"not an archive at all" * 100, b""):
        with pytest.raises(ArchiveError):
            save_demo(io.BytesIO(junk), "match.dem" + kind, tmp_path / "match.dem")
    assert os.listdir(tmp_path) == []
