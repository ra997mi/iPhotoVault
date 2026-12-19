"""Cheap format checks: does a downloaded file look like the media type its name claims?

This catches truncated or HTML-error-page downloads without decoding the file.
Originals are opened read-only and never modified.
"""

from __future__ import annotations

from pathlib import Path

_ISO_BMFF_BOXES = {b"ftyp", b"wide", b"mdat", b"moov", b"free", b"skip", b"pnot", b"uuid"}
_ISO_BMFF_EXT = {".heic", ".heif", ".mov", ".mp4", ".m4v", ".3gp", ".hevc", ".avif"}


def looks_valid(path: Path) -> tuple[bool, str]:
    ok, reason = _check(Path(path))
    return ok, ("" if ok else reason)


def _check(path: Path) -> tuple[bool, str]:
    try:
        size = path.stat().st_size
        if size == 0:
            return False, "empty file"
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError as exc:
        return False, f"cannot read ({exc.strerror})"
    ext = path.suffix.lower()
    if head.lstrip().startswith((b"<!DOCTYPE", b"<html", b"<?xml", b"{")) and ext != ".xmp":
        return False, "contains a web page or error message instead of media"
    if ext in _ISO_BMFF_EXT:
        return (head[4:8] in _ISO_BMFF_BOXES, "not a valid HEIC/MOV/MP4 container")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff"), "not a valid JPEG"
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n"), "not a valid PNG"
    if ext in (".tif", ".tiff", ".dng", ".nef", ".arw", ".cr2", ".orf", ".rw2"):
        return head[:4] in (b"II*\x00", b"MM\x00*", b"IIRO", b"IIU\x00"), "not a valid TIFF/RAW"
    if ext == ".gif":
        return head.startswith(b"GIF8"), "not a valid GIF"
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP", "not a valid WebP"
    return True, ""
