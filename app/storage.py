"""Disk space for the Storage page: how big the data folders are, and deleting a render's working
files (data/renders/<job id>: raw CS2 recordings and clip pieces), which nothing needs once its video
is finished."""
import os
import shutil
from pathlib import Path


def tree_size(path: Path) -> int:
    """Bytes of every file under path. A file that vanishes or can't be read counts as nothing."""
    total = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def render_folders(renders_dir: Path) -> list[dict]:
    """One {"id", "size", "mtime"} per job folder, newest first."""
    out = []
    for p in renders_dir.iterdir() if renders_dir.is_dir() else ():
        if p.is_dir():
            out.append({"id": p.name, "size": tree_size(p), "mtime": p.stat().st_mtime})
    return sorted(out, key=lambda r: -r["mtime"])


def remove_folder(path: Path) -> int:
    """Deletes the folder and returns the bytes freed. Windows won't delete a file another program has
    open; those stay, and the number is what actually went."""
    before = tree_size(path)
    shutil.rmtree(path, ignore_errors=True)
    return before - (tree_size(path) if path.exists() else 0)
