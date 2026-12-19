"""Builds icloudpd argument lists. Everything returned here is also checked by the guard."""

from __future__ import annotations

from pathlib import Path

from app.security.credentials import normalize_apple_id
from app.security.icloudpd_guard import validate_args
from app.storage.layout import LibraryLayout

TEMP_SUFFIX = ".pvpart"  # icloudpd writes here first, then renames into place


def _global(settings) -> list[str]:
    return ["--no-progress-bar", "--log-level", "info", "--domain", settings.icloud_domain,
            "--password-provider", "keyring", "--mfa-provider", "console"]


def _user(apple_id: str, session_dir: Path) -> list[str]:
    return ["--cookie-directory", str(session_dir), "--username", normalize_apple_id(apple_id)]


def auth_args(apple_id: str, session_dir: Path, settings) -> list[str]:
    args = _global(settings) + ["--auth-only"]
    if settings.advanced_data_protection:
        args.append("--adp-web-access")
    return validate_args(args + _user(apple_id, session_dir))


def _layout_args(layout: LibraryLayout, settings) -> list[str]:
    args = ["--directory", str(layout.photos_dir),
            "--folder-structure", settings.folder_structure,
            "--size", "original"]
    if settings.download_edited_versions:
        args += ["--size", "adjusted"]
    if settings.download_live_photos:
        args += ["--live-photo-size", "original"]
        if layout.separate_live_photos:
            args += ["--live-photo-directory", str(layout.live_dir)]
    else:
        args.append("--skip-live-photos")
    if layout.separate_videos:
        args += ["--video-directory", str(layout.videos_dir)]
    if settings.write_xmp_sidecars:
        args.append("--xmp-sidecar")
    args += ["--keep-unicode-in-filenames", "--temp-suffix", TEMP_SUFFIX,
             "--file-match-policy",
             "name-id7" if settings.file_naming == "original_with_id" else "name-size-dedup-with-suffix"]
    return args


HIDDEN_ALBUM = "Hidden"  # pyicloud_ipd smart album; the whole-library listing leaves it out


def download_args(apple_id: str, session_dir: Path, layout: LibraryLayout, settings, *,
                  incremental: bool, album: str | None = None) -> list[str]:
    """Download the whole library, or one album (used for Hidden, with layout.hidden)."""
    args = _global(settings) + _layout_args(layout, settings)
    if album:
        args += ["--album", album]
    if incremental:
        args += ["--until-found", str(settings.incremental_until_found)]
    return validate_args(args + _user(apple_id, session_dir))


def list_albums_args(apple_id: str, session_dir: Path, settings) -> list[str]:
    return validate_args(_global(settings) + ["--list-albums"] + _user(apple_id, session_dir))


def album_listing_args(apple_id: str, session_dir: Path, settings, album: str,
                       empty_root: Path) -> list[str]:
    """List every file of one album: against an empty folder icloudpd prints all paths."""
    layout = LibraryLayout(empty_root, settings.separate_videos_folder,
                           settings.separate_live_photos_folder)
    args = (_global(settings) + _layout_args(layout, settings)
            + ["--album", album, "--only-print-filenames"])
    return validate_args(args + _user(apple_id, session_dir))
