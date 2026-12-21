"""Atomic file placement: write to a temporary file, verify, then rename into place.

By default an existing destination is never replaced, so a valid original can
never be overwritten by a later (possibly smaller or corrupt) copy.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

log = logging.getLogger(__name__)

TEMP_SUFFIX = ".pvtmp"


def temp_path_for(dest: Path) -> Path:
    return dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:12]}{TEMP_SUFFIX}")


def _fsync_dir(directory: Path) -> None:
    if sys.platform == "win32":
        return  # Directory fsync is not supported on Windows; NTFS journals the rename.
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def flush_to_disk(path: Path) -> None:
    """Wait until a file another program wrote (icloudpd does not wait) is really on the disk,
    so a record of it can never outlive its content in a power cut. Changes nothing in it."""
    try:
        with open(path, "r+b") as fh:      # Windows only flushes files opened for writing
            os.fsync(fh.fileno())
    except PermissionError:
        log.info("Could not flush %s (read-only or in use)", path.name)


def rename_no_overwrite(src: Path, dest: Path) -> None:
    """Atomically move src to dest on the same volume; FileExistsError if dest exists."""
    if sys.platform == "win32":
        os.rename(src, dest)  # MoveFileEx without REPLACE_EXISTING: fails if dest exists
        return
    try:
        os.link(src, dest)  # fails with FileExistsError if dest exists
    except FileExistsError:
        raise
    except OSError:
        # File systems without hard links (exFAT/FAT32 mounted on Linux).
        if dest.exists():
            raise FileExistsError(dest)
        os.replace(src, dest)
        return
    os.unlink(src)


def place_file(src: Path, dest: Path, *, overwrite: bool = False) -> Path:
    """Move a verified temp file into its final location."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if overwrite:
        os.replace(src, dest)
    else:
        rename_no_overwrite(src, dest)
    _fsync_dir(dest.parent)
    return dest


@contextmanager
def atomic_write(dest: Path, *, overwrite: bool = False) -> Iterator[BinaryIO]:
    dest = Path(dest)
    if not overwrite and dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = temp_path_for(dest)
    fh = open(tmp, "xb")
    try:
        yield fh
        fh.flush()
        os.fsync(fh.fileno())
        fh.close()
        place_file(tmp, dest, overwrite=overwrite)
    except BaseException:
        if not fh.closed:
            fh.close()
        tmp.unlink(missing_ok=True)
        raise


def atomic_move(src: Path, dest: Path, *, overwrite: bool = False) -> Path:
    """Move a file, possibly across volumes (e.g. staging on C: to an external D:)."""
    src, dest = Path(src), Path(dest)
    if not overwrite and dest.exists():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        return place_file(src, dest, overwrite=overwrite)
    except FileExistsError:
        raise
    except OSError as exc:
        if not _is_cross_device(exc):
            raise
    # Different volume: copy to a temp file next to dest, fsync, then rename.
    tmp = temp_path_for(dest)
    try:
        with open(src, "rb") as fin, open(tmp, "xb") as fout:
            shutil.copyfileobj(fin, fout, 1024 * 1024)
            fout.flush()
            os.fsync(fout.fileno())
        shutil.copystat(src, tmp)
        place_file(tmp, dest, overwrite=overwrite)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    src.unlink()
    return dest


def _is_cross_device(exc: OSError) -> bool:
    return getattr(exc, "errno", None) == 18 or getattr(exc, "winerror", None) == 17


def cleanup_stale_temp_files(root: Path, suffixes: tuple[str, ...] = (TEMP_SUFFIX,)) -> int:
    """Remove leftovers of interrupted writes (temporary files only, never media)."""
    removed = 0
    if not Path(root).exists():
        return 0
    for p in Path(root).rglob("*"):
        if not p.name.endswith(suffixes) or not p.is_file():
            continue
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed
