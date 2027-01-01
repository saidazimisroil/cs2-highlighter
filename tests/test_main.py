import gzip
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

import app.main as main
from app.parser import source_of


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    demos, output = tmp_path / "demos", tmp_path / "output"
    demos.mkdir()
    output.mkdir()
    monkeypatch.setattr(main, "DEMOS_DIR", demos)
    monkeypatch.setattr(main, "INDEX", demos / "index.json")
    monkeypatch.setattr(main, "OUTPUT_DIR", output)
    return tmp_path, demos, output


def test_delete_removes_uploaded_copies_but_never_the_users_own_file(dirs):
    tmp, demos, _ = dirs
    upload, own = demos / "abc_match.dem", tmp / "own.dem"
    upload.write_bytes(b"x")
    own.write_bytes(b"x")
    a, b = main._register(upload, "match.dem"), main._register(own, "own.dem")
    assert main.delete_demo(a) == {"deleted_file": True} and not upload.exists()
    assert main.delete_demo(b) == {"deleted_file": False} and own.exists()
    assert json.loads((demos / "index.json").read_text()) == {}


def test_an_archive_added_by_path_is_unpacked_into_the_apps_folder_once(dirs):
    tmp, demos, _ = dirs
    archive = tmp / "1-3fe4f39f-1-1.dem.gz"
    archive.write_bytes(gzip.compress(b"demo bytes"))
    a = main._add_archive(archive, "1-3fe4f39f-1-1.dem")
    entry = json.loads((demos / "index.json").read_text())[a]
    copy = Path(entry["path"])
    assert copy.parent == demos and copy.read_bytes() == b"demo bytes" and entry["name"] == "1-3fe4f39f-1-1.dem"
    assert main._add_archive(archive, "1-3fe4f39f-1-1.dem") == a  # the same archive again: no second copy
    assert len(list(demos.glob("*.dem"))) == 1
    assert main.delete_demo(a) == {"deleted_file": True} and archive.exists()  # the archive is the user's
    assert main._add_archive(archive, "1-3fe4f39f-1-1.dem") != a and len(list(demos.glob("*.dem"))) == 1


def test_a_broken_archive_is_a_400_and_isnt_registered(dirs):
    tmp, demos, _ = dirs
    archive = tmp / "match.dem.zst"
    archive.write_bytes(b"cut off")
    with pytest.raises(HTTPException) as e:
        main._add_archive(archive, "match.dem")
    assert e.value.status_code == 400 and "match.dem.zst" in e.value.detail
    assert list(demos.iterdir()) == []


def test_saved_videos_cant_escape_the_output_folder(dirs):
    tmp, _, output = dirs
    (tmp / "secret.mp4").write_bytes(b"x")
    (output / "de_nuke_me_abc123.mp4").write_bytes(b"x")
    assert str(main.get_saved_video("de_nuke_me_abc123.mp4").path).endswith("de_nuke_me_abc123.mp4")
    for name in ("../secret.mp4", r"..\secret.mp4", "index.json"):
        with pytest.raises(HTTPException):
            main.get_saved_video(name)


def test_old_video_names_are_read_back():
    def info(name):
        return {k: v for k, v in main._video_info_from_name(name).items() if k in ("map", "player", "mode")}
    assert info("de_nuke_diaS_6dea75a80b") == {"map": "de_nuke", "player": "diaS", "mode": "best"}
    assert info("de_nuke_STARK_awp_miss_45d1f01e6b") == {"map": "de_nuke", "player": "STARK", "mode": "awp_miss"}
    assert info("de_dust2_far_cry001_1940f0a6a8")["player"] == "far_cry001"
    assert info("de_dust2_rifl_utility_1940f0a6a8") == {"map": "de_dust2", "player": "rifl", "mode": "utility"}


def test_source_from_server_name():
    assert source_of("FACEIT.com register to play here") == "FACEIT"
    assert source_of("XPLAY.GG – CS2 Matches #280") == "xPlay"
    assert source_of("Valve Counter-Strike 2 eu_west Server") == "Valve MM"
    assert source_of(None) == "Other"
