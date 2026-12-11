"""Checks whether the installed HLAE knows the installed CS2 version, and updates HLAE from GitHub.

After a CS2 update, an older AfxHookSource2 fails its address scans and CS2 starts with
"Problem in ...AfxHookSource2\\addresses.cpp" / "Failed to detour DeathMsg functions" dialogs.
advancedfx releases a fixed HLAE within days and logs it as "Adjusted to CS2 update (x.y.z.w)"
in AfxHookSource2_changelog.xml, which is what the check below reads.
"""
import json
import os
import re
import shutil
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .config import DATA_DIR, find_hlae

LATEST_URL = "https://api.github.com/repos/advancedfx/advancedfx/releases/latest"
USER_AGENT = "cs2-highlights"
KEEP = {Path("ffmpeg", "ffmpeg.ini")}  # the app's FFmpeg setting for HLAE (see hlae._ensure_ffmpeg_ini)
_ADJUSTED = re.compile(r"Adjusted to CS2 update \((\d+(?:\.\d+)+)\)")


class UpdateError(Exception):
    pass


def ver(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in s.split("."))


def ver_str(v: tuple[int, ...]) -> str:
    return ".".join(map(str, v))


def _xml(path: Path):
    try:
        return ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None


def installed_info(hlae_exe) -> dict:
    """{"version": "2.193.0" | None, "supports_cs2": (1, 42, 0, 1) | None}"""
    info = {"version": None, "supports_cs2": None}
    if not hlae_exe:
        return info
    folder = Path(hlae_exe).parent
    root = _xml(folder / "changelog.xml")
    if root is not None:
        for rel in root.iter("release"):
            if (rel.findtext("name") or "").strip() == "HLAE":
                info["version"] = (rel.findtext("version") or "").strip() or None
                break
    root = _xml(folder / "AfxHookSource2_changelog.xml")
    if root is not None:
        found = [ver(m) for c in root.iter("change") for m in _ADJUSTED.findall(c.text or "")]
        info["supports_cs2"] = max(found) if found else None
    return info


def support_warning(hlae_exe, cs2_patch: tuple[int, ...] | None) -> str | None:
    """A warning when CS2 is newer than the last CS2 update this HLAE was adjusted to. Not every
    CS2 patch breaks HLAE, so this is a hint, not a block."""
    info = installed_info(hlae_exe)
    if not cs2_patch or not info["supports_cs2"] or cs2_patch <= info["supports_cs2"]:
        return None
    name = f"HLAE {info['version']}" if info["version"] else "HLAE"
    return (f"{name} was made for CS2 {ver_str(info['supports_cs2'])}, but CS2 is now {ver_str(cs2_patch)}. "
            "If CS2 shows AfxHookSource2 errors when a render starts, update HLAE.")


def latest_release() -> tuple[str, str]:
    """(version, zip download URL) of the newest HLAE release."""
    req = urllib.request.Request(LATEST_URL, headers={"User-Agent": USER_AGENT,
                                                      "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
    except Exception as e:
        raise UpdateError(f"Couldn't reach GitHub to check for an HLAE update ({e}).") from e
    for a in data.get("assets", []):
        if re.fullmatch(r"hlae_[\d_]+\.zip", a.get("name", "")):
            return data.get("tag_name", "").lstrip("v"), a["browser_download_url"]
    raise UpdateError(f"The latest HLAE release ({data.get('tag_name')}) has no zip to download.")


def find_root(extracted: Path) -> Path:
    """The folder in an extracted HLAE zip that holds HLAE.exe (the zip root or a subfolder)."""
    hits = sorted(extracted.rglob("HLAE.exe"), key=lambda p: len(p.parts))
    if not hits:
        raise UpdateError("The downloaded zip has no HLAE.exe in it.")
    return hits[0].parent


def install(src: Path, dest: Path) -> None:
    """Copies an extracted HLAE over dest, keeping the files in KEEP."""
    for f in src.rglob("*"):
        rel = f.relative_to(src)
        if f.is_dir() or (rel in KEEP and (dest / rel).exists()):
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(f, dest / rel)
        except PermissionError as e:
            raise UpdateError(f"Couldn't replace {dest / rel}: it is in use or needs admin rights. "
                              "Close HLAE and CS2 and try again.") from e


def update_hlae(log=print) -> dict:
    """Installs the newest HLAE over the one the app uses. Returns {"version", "message"}."""
    from .hlae import _running
    for exe in ("HLAE.exe", "cs2.exe"):
        if _running(exe):
            raise UpdateError(f"{exe} is running. Close it, then update HLAE.")
    current = find_hlae()
    dest = Path(current).parent if current else Path(os.environ.get("LOCALAPPDATA", "")) / "HLAE"
    have = installed_info(current)["version"]
    latest, url = latest_release()
    if have and ver(have) >= ver(latest):
        return {"version": have, "message": f"HLAE {have} is already the newest version."}
    log(f"Downloading HLAE {latest}…")
    tmp_root = DATA_DIR / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tmp_root) as tmp:
        zpath = Path(tmp) / "hlae.zip"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=120) as r, open(zpath, "wb") as f:
                shutil.copyfileobj(r, f)
            with zipfile.ZipFile(zpath) as z:
                z.extractall(Path(tmp) / "x")
        except (OSError, zipfile.BadZipFile) as e:
            raise UpdateError(f"Couldn't download HLAE {latest} ({e}).") from e
        dest.mkdir(parents=True, exist_ok=True)
        install(find_root(Path(tmp) / "x"), dest)
    log(f"Installed HLAE {latest} in {dest}.")
    was = f" (was {have})" if have else ""
    return {"version": latest, "message": f"Updated HLAE to {latest}{was}."}
