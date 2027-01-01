"""Demo downloads come compressed: FACEIT's are .dem.zst, Valve's .dem.bz2, others .dem.gz. Each is
one compressed file with no folders inside, so unpacking is a streamed copy."""
import bz2
import gzip
from pathlib import Path
from typing import BinaryIO, Iterator

import zstandard

CHUNK = 4 * 1024 * 1024
MAX_WINDOW = 2 ** 31  # the most zstd allows; the library's default refuses files made with --long


class ArchiveError(Exception):
    """The archive can't be unpacked. The message is shown to the user."""


def _chunks(f: BinaryIO) -> Iterator[bytes]:
    while chunk := f.read(CHUNK):
        yield chunk


def _zst_chunks(src: BinaryIO) -> Iterator[bytes]:
    """zstandard's own stream reader returns what it has when the file is cut off, with no error. So
    this goes frame by frame and checks that the last one ended."""
    dctx = zstandard.ZstdDecompressor(max_window_size=MAX_WINDOW)
    frame, open_frame = dctx.decompressobj(), False
    for data in _chunks(src):
        while data:
            open_frame = True
            yield frame.decompress(data)
            if not frame.eof:
                break
            data, frame, open_frame = frame.unused_data, dctx.decompressobj(), False
    if open_frame:
        raise EOFError("the file ends before the compressed data does")


# gzip and bz2 raise EOFError by themselves when the file is cut off
READERS = {
    ".zst": _zst_chunks,
    ".gz": lambda src: _chunks(gzip.GzipFile(fileobj=src)),
    ".bz2": lambda src: _chunks(bz2.BZ2File(src)),
}
KINDS = "a .dem file, or a .dem.zst / .dem.gz / .dem.bz2 archive"


def is_archive(filename: str) -> bool:
    return Path(filename).suffix.lower() in READERS


def demo_name(filename: str) -> str | None:
    """The demo's own name: "match.dem" for match.dem and for match.dem.zst. None if it's neither."""
    name = Path(filename).name
    if is_archive(name):
        name = name[:name.rindex(".")]
    return name if name.lower().endswith(".dem") else None


def save_demo(src: BinaryIO, filename: str, dest: Path) -> None:
    """Writes the demo in `src` (the open file `filename`) to `dest`, unpacking it if it's an archive.
    Nothing is left at `dest` when it fails."""
    archive = is_archive(filename)
    chunks = READERS[Path(filename).suffix.lower()](src) if archive else _chunks(src)
    part = dest.with_name(dest.name + ".part")
    try:
        with part.open("wb") as out:
            for chunk in chunks:
                out.write(chunk)
        if archive and not part.stat().st_size:
            raise EOFError("there is nothing in it")
        part.replace(dest)
    except (zstandard.ZstdError, EOFError, OSError) as e:
        if not archive:
            raise
        raise ArchiveError(f"Couldn't unpack {Path(filename).name} ({e}). "
                           "If the download was cut off, download it again.") from e
    finally:
        part.unlink(missing_ok=True)
