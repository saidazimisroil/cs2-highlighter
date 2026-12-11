import zipfile

from app.hlae_update import find_root, install, installed_info, support_warning

HLAE_LOG = """<?xml version="1.0" encoding="UTF-8"?>
<changelog>
<release><name>HLAE</name><version>2.193.0</version><changes>
<change type="updated">Included AfxHookSource2 0.42.0</change></changes></release>
<release><name>HLAE</name><version>2.192.10</version><changes/></release>
</changelog>"""

HOOK_LOG = """<?xml version="1.0" encoding="UTF-8"?>
<changelog>
<release><name>AfxHookSource2</name><version>0.42.0</version><changes>
<change type="fixed">Fixed something else</change></changes></release>
<release><name>AfxHookSource2</name><version>0.41.9</version><changes>
<change type="fixed">Adjusted to CS2 update (1.41.8.5)</change>
<change type="fixed">Adjusted to CS2 update (1.41.10.0). Thanks @someone</change>
<change type="fixed">Adjusted to CS2 update (1.41.6.8)</change></changes></release>
</changelog>"""


def _hlae(tmp_path):
    (tmp_path / "changelog.xml").write_text(HLAE_LOG, encoding="utf-8")
    (tmp_path / "AfxHookSource2_changelog.xml").write_text(HOOK_LOG, encoding="utf-8")
    exe = tmp_path / "HLAE.exe"
    exe.write_bytes(b"")
    return exe


def test_installed_info_reads_version_and_newest_supported_cs2(tmp_path):
    info = installed_info(_hlae(tmp_path))
    assert info == {"version": "2.193.0", "supports_cs2": (1, 41, 10, 0)}  # numeric, not text order


def test_installed_info_without_changelogs(tmp_path):
    (tmp_path / "HLAE.exe").write_bytes(b"")
    assert installed_info(tmp_path / "HLAE.exe") == {"version": None, "supports_cs2": None}
    assert installed_info(None) == {"version": None, "supports_cs2": None}


def test_support_warning(tmp_path):
    exe = _hlae(tmp_path)
    assert support_warning(exe, (1, 41, 10, 0)) is None
    assert support_warning(exe, (1, 41, 9, 9)) is None
    assert support_warning(exe, None) is None
    w = support_warning(exe, (1, 42, 0, 1))
    assert "HLAE 2.193.0" in w and "1.41.10.0" in w and "1.42.0.1" in w


def test_support_warning_skipped_without_changelog(tmp_path):
    (tmp_path / "HLAE.exe").write_bytes(b"")
    assert support_warning(tmp_path / "HLAE.exe", (9, 9, 9, 9)) is None


def _extract(tmp_path, files):
    tmp_path.mkdir(parents=True, exist_ok=True)
    zpath = tmp_path / "hlae.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    out = tmp_path / "x"
    with zipfile.ZipFile(zpath) as z:
        z.extractall(out)
    return out


def test_find_root_at_zip_root_or_in_subfolder(tmp_path):
    a = _extract(tmp_path / "a", {"HLAE.exe": "", "x64/AfxHookSource2.dll": ""})
    assert find_root(a) == a
    b = _extract(tmp_path / "b", {"hlae_2_193_2/HLAE.exe": "", "hlae_2_193_2/x64/AfxHookSource2.dll": ""})
    assert find_root(b) == b / "hlae_2_193_2"


def test_install_replaces_files_but_keeps_ffmpeg_ini(tmp_path):
    src = _extract(tmp_path, {"HLAE.exe": "new", "x64/AfxHookSource2.dll": "new",
                              "ffmpeg/ffmpeg.ini": "default", "ffmpeg/readme.advancedfx.txt": "new"})
    dest = tmp_path / "HLAE"
    (dest / "ffmpeg").mkdir(parents=True)
    (dest / "HLAE.exe").write_text("old")
    (dest / "ffmpeg" / "ffmpeg.ini").write_text("mine")
    (dest / "extra.txt").write_text("kept")
    install(find_root(src), dest)
    assert (dest / "HLAE.exe").read_text() == "new"
    assert (dest / "x64" / "AfxHookSource2.dll").read_text() == "new"
    assert (dest / "ffmpeg" / "ffmpeg.ini").read_text() == "mine"
    assert (dest / "ffmpeg" / "readme.advancedfx.txt").read_text() == "new"
    assert (dest / "extra.txt").read_text() == "kept"


def test_install_adds_ffmpeg_ini_when_missing(tmp_path):
    src = _extract(tmp_path, {"HLAE.exe": "", "ffmpeg/ffmpeg.ini": "default"})
    dest = tmp_path / "HLAE"
    dest.mkdir()
    install(find_root(src), dest)
    assert (dest / "ffmpeg" / "ffmpeg.ini").read_text() == "default"
