"""iCloud viewer: read the selected account's iCloud library to look at it.

Look only:
- Every request goes through a read-only guard: GETs (media) and a short list of POST
  endpoints that only read. Anything else is refused before it is sent.
- Works on its own copy of icloudpd's session files, copied under the backup's session lock;
  icloudpd's files are never written. A session that is no longer valid raises
  SessionExpired: the viewer never asks for a password or a verification code.
- Signed download links are secrets: kept in CloudItem (out of repr), never logged or saved.
"""

from __future__ import annotations

import logging
import re
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from pathlib import Path
from urllib.parse import urlparse

from app.workers.locks import FileLock

log = logging.getLogger(__name__)

READ_ONLY_POST = (
    re.compile(r"/setup/ws/1/validate$"),
    re.compile(r"/records/query$"),
    re.compile(r"/internal/records/query/batch$"),
    re.compile(r"/zones/list$"),
    re.compile(r"/setup/ws/1/requestWebAccessState$"),
)
SMART_ALBUMS_SHOWN = ("Favorites", "Videos", "Live", "Panoramas", "Screenshots", "Selfies",
                      "Bursts", "Slo-mo", "Time-lapse", "Portrait", "Long Exposure", "Animated")
MAX_FETCH = 40 * 1024 * 1024        # a medium JPEG is a few MB; refuse anything absurd
MAX_THUMB = 2 * 1024 * 1024
QUIET_LOGGERS = ("app.vendor", "pyicloud_ipd", "urllib3")   # they log URLs (signed links) at DEBUG


class SessionExpired(Exception):
    """No valid iCloud session: sign in on the iCloud Account page."""


class ViewerBusy(Exception):
    """A backup or sign-in holds the session right now."""


class RefusedRequest(RuntimeError):
    pass


@dataclass(frozen=True)
class CloudItem:
    id: str
    filename: str
    size: int
    created: datetime | None
    width: int
    height: int
    kind: str                                   # "photo" or "video"
    thumb_url: str = field(default="", repr=False)
    medium_url: str = field(default="", repr=False)
    video_url: str = field(default="", repr=False)     # videos: Apple's H.264 medium copy


def is_read_only_request(method: str, url: str) -> bool:
    m = method.upper()
    if m == "GET":
        return True
    path = urlparse(url).path
    return m == "POST" and any(p.search(path) for p in READ_ONLY_POST)


_guard_lock = threading.Lock()
_guard_installed = False


def install_read_only_guard() -> None:
    global _guard_installed
    with _guard_lock:
        if _guard_installed:
            return
        from app.vendor.pyicloud_ipd.session import PyiCloudSession
        original = PyiCloudSession.request

        def guarded(self, method, url, **kwargs):  # type: ignore[no-untyped-def]
            if not is_read_only_request(method, url):
                raise RefusedRequest(f"refused {method.upper()} {urlparse(url).path}")
            return original(self, method, url, **kwargs)

        PyiCloudSession.request = guarded  # type: ignore[method-assign]
        _guard_installed = True
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def session_file_names(apple_id: str) -> list[str]:
    """pyicloud_ipd's own naming: the Apple ID's word characters, plus ".session"."""
    stem = "".join(c for c in apple_id.strip().lower() if re.match(r"\w", c))
    return [stem, stem + ".session"]


def copy_session(session_dir: Path, apple_id: str, dst: Path, *, wait: float = 10) -> None:
    names = session_file_names(apple_id)
    if not all((session_dir / n).exists() for n in names):
        raise SessionExpired("No saved iCloud sign-in for this account.")
    lock = FileLock(session_dir / ".session.lock")
    if not lock.acquire(timeout=wait):
        if all((dst / n).exists() for n in names):
            return                      # a backup is running: the last copy still works
        raise ViewerBusy("A backup is running and is using the iCloud sign-in. "
                         "Try again when it has finished.")
    try:
        if dst.exists():
            shutil.rmtree(dst)
        dst.mkdir(parents=True)
        for n in names:
            shutil.copy2(session_dir / n, dst / n)
    finally:
        lock.release()


def forget_viewer_session(paths, account_id) -> None:
    """Remove the viewer's copy of an account's sign-in (sign out, account removed)."""
    shutil.rmtree(Path(paths.root) / "ViewerSession" / str(account_id or 0), ignore_errors=True)


def page_bounds(count: int, offset: int, limit: int) -> tuple[int, int]:
    """iCloud lists oldest first. For newest-first rows [offset, offset+limit), return the
    iCloud start offset and how many items to read (then reverse them)."""
    end = max(count - offset, 0)
    start = max(end - limit, 0)
    return start, end - start


def _item(asset) -> CloudItem | None:  # type: ignore[no-untyped-def]
    from app.vendor.pyicloud_ipd.item_type import AssetItemType
    from app.vendor.pyicloud_ipd.version_size import AssetVersionSize
    try:
        versions = asset.versions
        thumb = versions.get(AssetVersionSize.THUMB)
        medium = versions.get(AssetVersionSize.MEDIUM)
        kind = "video" if asset.item_type == AssetItemType.MOVIE else "photo"
        thumb_url = thumb.url if thumb else ""
        video_url = ""
        if kind == "video":
            video_url = medium.url if medium else ""
            # a video's THUMB/MEDIUM are videos; its poster frames are JPEGs
            fields = asset._master_record.get("fields", {})
            small = fields.get("resJPEGThumbRes")
            big = fields.get("resJPEGMedRes") or small
            thumb_url = small["value"]["downloadURL"] if small else ""
            medium_url = big["value"]["downloadURL"] if big else ""
        else:
            medium_url = medium.url if medium else ""
        w, h = asset.dimensions
        return CloudItem(asset.id, asset.filename, int(asset.size or 0),
                         asset.created if asset.has_asset_date else None, int(w or 0), int(h or 0),
                         kind, thumb_url=thumb_url, medium_url=medium_url, video_url=video_url)
    except Exception as exc:             # one odd record must not break the whole page
        log.warning("Skipped an iCloud item that could not be read (%s)", type(exc).__name__)
        return None


class ICloudLibrary:
    """One account's iCloud library, read only. Use from one worker thread (fetch() may be
    called from any thread)."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.apple_id = ctx.settings.apple_id
        self.domain = ctx.settings.icloud_domain or "com"
        self.copy_dir = ctx.paths.root / "ViewerSession" / str(ctx.account_id or 0)
        self.api = None
        self._albums = None

    def open(self) -> None:
        if not self.apple_id:
            raise SessionExpired("No Apple ID is set for this account.")
        install_read_only_guard()
        copy_session(Path(self.ctx.session_dir), self.apple_id, self.copy_dir)
        from app.vendor.pyicloud_ipd.base import PyiCloudService
        from app.vendor.pyicloud_ipd import exceptions as e
        refused = (e.PyiCloudFailedLoginException, e.PyiCloud2SARequiredException,
                   e.PyiCloudNoStoredPasswordAvailableException, e.NoStoredPasswordAvailable,
                   e.PyiCloud2SARequiredError, e.PyiCloudFailedMFAException)
        try:
            api = PyiCloudService(self.domain, self.apple_id, password_provider=lambda: None,
                                  cookie_directory=str(self.copy_dir))
        except refused as exc:          # offline or Apple down is NOT "expired": re-raised
            raise SessionExpired("The iCloud sign-in has expired.") from exc
        if api.requires_2fa or api.requires_2sa:
            raise SessionExpired("The iCloud sign-in has expired.")
        self.api = api

    def _album(self, key: str):  # type: ignore[no-untyped-def]
        photos = self.api.photos
        if key == "all":
            return photos.all
        if key == "hidden":
            return photos.hidden
        if self._albums is None:
            self._albums = photos.albums       # each call re-reads the list from iCloud
        return self._albums[key]

    def albums(self) -> list[tuple[str, str]]:
        out = [("all", "Library"), ("hidden", "Hidden")]
        try:
            self._albums = self.api.photos.albums
            names = set(self._albums)
        except Exception:
            names = set()
        out += [(n, n) for n in SMART_ALBUMS_SHOWN if n in names]
        return out

    def count(self, album: str) -> int:
        return len(self._album(album))

    def page(self, album: str, offset: int, limit: int = 100) -> list[CloudItem]:
        start, n = page_bounds(self.count(album), offset, limit)
        if n <= 0:
            return []
        a = self._album(album)
        a.offset = start
        items = [_item(x) for x in islice(a.photos, n)]
        return [i for i in reversed(items) if i is not None]

    def fresh_item(self, album: str, row: int, item_id: str) -> CloudItem | None:
        """Read one item again for a fresh signed link (links expire). None if it moved."""
        found = self.page(album, row, 1)
        return found[0] if found and found[0].id == item_id else None

    def fetch(self, url: str, limit: int = MAX_FETCH) -> bytes:
        """Download a thumbnail or preview into memory. Signed links need no cookies."""
        import requests
        if not url:
            return b""
        with requests.get(url, timeout=30, stream=True) as r:
            r.raise_for_status()
            data = bytearray()
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) > limit:
                    raise ValueError("preview too large")
            return bytes(data)
