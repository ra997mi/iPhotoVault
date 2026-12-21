"""Backup-folder layout and media classification.

    <backup>\\Photos\\2025\\2025-06\\IMG_1234.HEIC
    <backup>\\Videos\\2025\\2025-06\\IMG_1250.MOV
    <backup>\\LivePhotos\\2025\\2025-06\\IMG_1234_HEVC.MOV
    <backup>\\Hidden\\Photos|Videos|LivePhotos\\...   iCloud's Hidden album, kept apart
    <backup>\\Quarantine\\...      damaged copies moved aside (never deleted)
    <backup>\\Database\\           snapshot of PhotoVault's database after each sync

RAW files stay next to their photos in Photos\\ (icloudpd has no separate RAW
folder) but are classified as RAW in the database and the browser.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PHOTO_EXT = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".gif", ".webp", ".bmp",
             ".avif", ".jxl", ".jp2"}
RAW_EXT = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2",
           ".crw", ".nrw", ".pef", ".srw"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".avi", ".3gp", ".hevc",
             ".3g2", ".mpg", ".mpeg", ".mkv", ".mts", ".m2ts", ".webm"}
IGNORED_PREFIXES = (".", "~$")
TEMP_SUFFIXES = (".pvpart", ".pvtmp", ".part")


HIDDEN_DIR = "Hidden"


@lru_cache(maxsize=16)
def _resolved(root: Path) -> Path:
    """The backup folder's real path, worked out once instead of for every file."""
    return root.resolve()


def _is_inside(path: Path, folder: Path) -> bool:
    """Same answer as `folder in path.parents` for absolute paths, without building every parent."""
    p, f = os.path.normcase(str(path)), os.path.normcase(str(folder)).rstrip("\\/")
    return p.startswith(f + os.sep)


def is_hidden_path(local_path: str | None) -> bool:
    """True for a database path (relative to the backup folder) inside Hidden\\."""
    return bool(local_path) and local_path.replace("/", "\\").lower().startswith(HIDDEN_DIR.lower() + "\\")


@dataclass(frozen=True)
class LibraryLayout:
    root: Path
    separate_videos: bool = True
    separate_live_photos: bool = True
    # Where Photos/Videos/LivePhotos live; root itself, or root\Hidden for the Hidden album.
    # Database keys stay relative to root either way.
    media_root: Path | None = None

    @classmethod
    def from_settings(cls, root: str | Path, settings) -> "LibraryLayout":
        return cls(Path(root), settings.separate_videos_folder,
                   settings.separate_live_photos_folder)

    @property
    def base(self) -> Path:
        return self.media_root or self.root

    @property
    def hidden(self) -> "LibraryLayout":
        """The same layout under <backup>\\Hidden, for iCloud's Hidden album."""
        return LibraryLayout(self.root, self.separate_videos, self.separate_live_photos,
                             self.root / HIDDEN_DIR)

    @property
    def photos_dir(self) -> Path:
        return self.base / "Photos"

    @property
    def videos_dir(self) -> Path:
        return self.base / "Videos" if self.separate_videos else self.photos_dir

    @property
    def live_dir(self) -> Path:
        return self.base / "LivePhotos" if self.separate_live_photos else self.photos_dir

    @property
    def quarantine_dir(self) -> Path:
        return self.root / "Quarantine"

    @property
    def database_snapshot_dir(self) -> Path:
        return self.root / "Database"

    def _own_dirs(self) -> list[Path]:
        seen, out = set(), []
        for d in (self.photos_dir, self.videos_dir, self.live_dir):
            if d not in seen:
                seen.add(d)
                out.append(d)
        return out

    def media_dirs(self) -> list[Path]:
        """Folders the indexer scans. The main layout always includes Hidden\\, even when
        the Hidden album is no longer backed up: files already there stay verified and
        are never reported missing."""
        if self.media_root is not None:
            return self._own_dirs()
        return self._own_dirs() + self.hidden._own_dirs()

    def scan_dirs(self) -> list[Path]:
        """media_dirs(), and Videos\\ and LivePhotos\\ also when new files no longer go there:
        what they hold is still backed up and must stay verified."""
        dirs = self.media_dirs()
        for base in (self.base, self.hidden.base):
            dirs += [d for d in (base / "Videos", base / "LivePhotos") if d not in dirs]
        return dirs

    def is_backup(self) -> bool:
        """True when an iPhotoVault backup was started here. Every backup folder has a Database
        folder, so another disk with the same drive letter is not mistaken for it."""
        return self.database_snapshot_dir.is_dir()

    def mark_as_backup(self) -> None:
        self.database_snapshot_dir.mkdir(parents=True, exist_ok=True)

    def ensure(self) -> None:
        for d in self._own_dirs():   # Hidden\ is created by icloudpd when there is something to put there
            d.mkdir(parents=True, exist_ok=True)
        self.mark_as_backup()   # also for AccountService.check_new_folder

    @staticmethod
    def forget_resolved_root() -> None:
        """Work out the backup folder's real path again (it may be a link that now points elsewhere)."""
        _resolved.cache_clear()

    def relative(self, path: Path) -> str:
        """Stable, Windows-style relative path used as the database key."""
        return Path(path).resolve().relative_to(_resolved(self.root)).as_posix().replace("/", "\\")

    def classify(self, path: Path) -> tuple[str, str] | None:
        """(media_type, asset_version) or None if the file is not media."""
        name = path.name
        if name.startswith(IGNORED_PREFIXES) or name.lower().endswith(TEMP_SUFFIXES):
            return None
        ext = path.suffix.lower()
        in_live = _is_inside(path, self.base / "LivePhotos") \
            or _is_inside(path, self.hidden.base / "LivePhotos")
        if ext in VIDEO_EXT:
            stem = path.stem.upper()
            if in_live or stem.endswith("_HEVC"):
                return "live_photo_video", "live_video"
            return "video", "original"
        if ext in RAW_EXT:
            return "raw", "original"
        if ext in PHOTO_EXT:
            version = "adjusted" if path.stem.lower().endswith("-adjusted") else "original"
            return "photo", version
        return None
