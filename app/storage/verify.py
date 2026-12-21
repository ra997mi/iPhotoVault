"""Cheap format checks: does a downloaded file start like a photo or video?

This catches empty, damaged or HTML-error-page downloads without decoding the file. A healthy
photo may carry another type's extension (a PNG named .JPG, as chat apps and web pages save
them): that is how it is in iCloud, so any known photo or video format is accepted.
Originals are opened read-only and never modified.
"""

from __future__ import annotations

from pathlib import Path

_ISO_BMFF_BOXES = {b"ftyp", b"wide", b"mdat", b"moov", b"free", b"skip", b"pnot", b"uuid"}
_ISO_BMFF_EXT = {".heic", ".heif", ".mov", ".mp4", ".m4v", ".3gp", ".hevc", ".avif"}


def _is_media(head: bytes) -> bool:
    return (head[4:8] in _ISO_BMFF_BOXES or head[:4] == b"RIFF" and head[8:12] in (b"WEBP", b"AVI ")
            or head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8", b"BM", b"FUJIFILM",
                                b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+", b"IIRO", b"IIU\x00",
                                b"\xff\x0a", b"\x00\x00\x00\x0cJXL ")))


def looks_valid(path: Path) -> tuple[bool, str]:
    """(ok, why not). Raises OSError when the file cannot be read: that says nothing about it."""
    ok, reason = _check(Path(path))
    return ok, ("" if ok else reason)


def _check(path: Path) -> tuple[bool, str]:
    if path.stat().st_size == 0:
        return False, "empty file"
    with open(path, "rb") as fh:
        head = fh.read(16)
    ext = path.suffix.lower()
    if head.lstrip().startswith((b"<!DOCTYPE", b"<html", b"<?xml", b"{")) and ext != ".xmp":
        return False, "contains a web page or error message instead of media"
    if _is_media(head):
        return True, ""
    if ext in _ISO_BMFF_EXT:
        return False, "not a valid HEIC/MOV/MP4 container"
    if ext in (".jpg", ".jpeg"):
        return False, "not a valid JPEG"
    if ext == ".png":
        return False, "not a valid PNG"
    if ext in (".tif", ".tiff", ".dng", ".nef", ".arw", ".cr2", ".orf", ".rw2"):
        return False, "not a valid TIFF/RAW"
    if ext == ".gif":
        return False, "not a valid GIF"
    if ext == ".webp":
        return False, "not a valid WebP"
    return True, ""
