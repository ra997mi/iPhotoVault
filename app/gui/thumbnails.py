"""Thumbnail generation for the media browser.

Originals are opened read-only and never changed. Thumbnails are small JPEGs in
%LOCALAPPDATA%\\PhotoVault\\Thumbnails, keyed by the file's SHA-256, made on a
thread pool so the window never freezes.
- Photos (HEIC/HEIF via pi-heif, JPEG, PNG, TIFF) through Pillow. pi-heif is the
  decode-only pillow-heif: no GPL HEVC encoder (x265) is shipped.
- RAW/DNG: Pillow reads the embedded preview where it can; otherwise a placeholder.
- Videos: a frame grabbed with ffmpeg when it is available; otherwise a placeholder.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap, QPolygonF

log = logging.getLogger(__name__)
THUMB_PX = 256

try:
    from PIL import Image, ImageOps
    try:
        import pi_heif
        pi_heif.register_heif_opener()
    except Exception:  # HEIC thumbnails unavailable, everything else still works
        pass
except Exception:  # pragma: no cover
    Image = None


def find_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def make_thumbnail(src: Path, dest: Path, media_type: str) -> dict:
    """Write a JPEG thumbnail; returns info such as {"width": .., "height": ..}."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    info: dict = {}
    if media_type in ("video", "live_photo_video"):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("ffmpeg not available")
        tmp = dest.with_suffix(".tmp.jpg")
        subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "0.5", "-i", str(src), "-frames:v", "1",
                        "-vf", f"scale={THUMB_PX}:-2", str(tmp)], check=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                       stdin=subprocess.DEVNULL, capture_output=True)
        tmp.replace(dest)
        return info
    if Image is None:
        raise RuntimeError("Pillow not available")
    with Image.open(src) as im:   # read-only
        info = {"width": im.width, "height": im.height}
        im = ImageOps.exif_transpose(im)
        im.thumbnail((THUMB_PX, THUMB_PX))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        tmp = dest.with_suffix(".tmp.jpg")
        im.save(tmp, "JPEG", quality=82)
    tmp.replace(dest)
    return info


def placeholder(kind: str, size: int = 160, dark: bool = False) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(QColor("#3A3A3A" if dark else "#E8E8E8"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    ink = QColor("#8A8A8A" if dark else "#A6A6A6")
    c, r = size / 2, size / 5
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    if kind in ("video", "live_photo_video"):
        p.drawEllipse(QPointF(c, c), r, r)          # a round play button
        p.setBrush(QColor("#3A3A3A" if dark else "#E8E8E8"))
        tri = QPolygonF([QPointF(c - r * 0.35, c - r * 0.5), QPointF(c - r * 0.35, c + r * 0.5),
                         QPointF(c + r * 0.55, c)])
        p.drawPolygon(tri)
    else:
        p.drawRoundedRect(QRectF(c - r, c - r * 0.75, 2 * r, 1.5 * r), r * 0.2, r * 0.2)
        p.setBrush(QColor("#3A3A3A" if dark else "#E8E8E8"))
        p.drawEllipse(QPointF(c, c), r * 0.45, r * 0.45)   # a simple camera
    p.end()
    return pm


class _Signals(QObject):
    done = Signal(str, bool)


class _Job(QRunnable):
    def __init__(self, key: str, src: Path, dest: Path, media_type: str, signals: _Signals) -> None:
        super().__init__()
        self.key, self.src, self.dest, self.media_type, self.signals = key, src, dest, media_type, signals

    def run(self) -> None:
        ok = False
        try:
            info = make_thumbnail(self.src, self.dest, self.media_type)
            if info:
                self.dest.with_suffix(".json").write_text(json.dumps(info))
            ok = True
        except Exception as exc:
            log.debug("No thumbnail for %s: %s", self.src.name, exc)
        self.signals.done.emit(self.key, ok)


class ThumbnailProvider(QObject):
    ready = Signal(str)  # sha256

    def __init__(self, cache_dir: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.cache_dir = cache_dir
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(max(2, min(4, QThreadPool.globalInstance().maxThreadCount())))
        self._signals = _Signals()
        self._signals.done.connect(self._finished)
        self._pending: set[str] = set()
        self._failed: set[str] = set()
        self._cache: dict[str, QPixmap] = {}
        self.dark = False

    def _path(self, sha: str) -> Path:
        return self.cache_dir / sha[:2] / f"{sha}.jpg"

    def info(self, sha: str) -> dict:
        p = self._path(sha).with_suffix(".json")
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}

    def get(self, sha: str, src: Path, media_type: str, size: QSize) -> QPixmap:
        key = sha
        if key in self._cache:
            return self._cache[key]
        path = self._path(sha)
        if path.exists():
            pm = QPixmap(str(path))
            if not pm.isNull():
                self._cache[key] = pm
                return pm
        if key not in self._pending and key not in self._failed and src.exists():
            self._pending.add(key)
            self.pool.start(_Job(key, src, path, media_type, self._signals))
        return placeholder(media_type, size.width(), self.dark)

    def _finished(self, key: str, ok: bool) -> None:
        self._pending.discard(key)
        if not ok:
            self._failed.add(key)
        self.ready.emit(key)

    def clear_memory(self) -> None:
        self._cache.clear()
