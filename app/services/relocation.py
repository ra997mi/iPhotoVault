"""Changing the backup destination.

With "copy existing backup": every verified file is copied to the new folder,
re-hashed while copying and compared with its recorded SHA-256. The setting only
switches to the new folder when every file copied correctly. The old folder is
never deleted - that is left to the user.

Without copying: the setting switches immediately and the next backup downloads
the whole library into the new folder (icloudpd only skips files it can see).
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.security.path_safety import is_within
from app.storage.atomic import atomic_write
from app.storage.disk import GB, check_destination
from app.storage.hashing import sha256_file
from app.storage.layout import LibraryLayout
from app.workers.locks import FileLock

log = logging.getLogger(__name__)


class RelocationError(Exception):
    pass


@dataclass
class RelocationResult:
    copied: int = 0
    skipped: int = 0
    bytes_copied: int = 0
    failures: list[str] = field(default_factory=list)
    switched: bool = False
    cancelled: bool = False


def _copy_verified(src: Path, dst: Path, expected_sha: str | None, cancel: threading.Event) -> int:
    h = hashlib.sha256()
    size = 0
    with open(src, "rb") as fin, atomic_write(dst) as fout:
        while chunk := fin.read(1024 * 1024):
            if cancel.is_set():
                raise InterruptedError
            h.update(chunk)
            fout.write(chunk)
            size += len(chunk)
        if expected_sha and h.hexdigest() != expected_sha:
            raise RelocationError(f"{src.name}: content does not match its recorded checksum")
    shutil.copystat(src, dst)
    return size


def _same_size(new: Path, row) -> bool:
    try:
        return (new / row["local_path"].replace("\\", "/")).stat().st_size == row["file_size"]
    except OSError:
        return False


def use_folder(ctx, new: str | Path, account_id: int | None) -> None:
    """Make `new` the backup folder. The caller has checked that it may be used.
    Recorded files that are not in it are missing from now on, until a backup brings them."""
    new = Path(new)
    absent = [r["id"] for r in ctx.media.completed_for_account(account_id) if not _same_size(new, r)] \
        if account_id is not None else []
    LibraryLayout(new).mark_as_backup()
    ctx.settings_service.update(backup_folder=str(new))
    if absent:
        ctx.media.mark_all_missing(absent, "Not in the new backup folder yet")
        ctx.sync.request_full_scan(account_id, "The backup folder was changed. The next backup "
                                               "looks for everything that is not in it.")


def relocate(ctx, new_root: str, *, copy_existing: bool, cancel: threading.Event | None = None,
             progress: Callable[[int, int, str], None] | None = None,
             lock_wait_s: float = 60) -> RelocationResult:
    """Change the backup folder, with no backup of this account running meanwhile: its new
    photos would stay behind in the old folder."""
    lock = FileLock(ctx.session_dir / ".session.lock")
    if not lock.acquire(timeout=lock_wait_s):
        raise RelocationError("A backup or sign-in of this account is still running. Try again "
                              "when it has stopped.")
    try:
        return _relocate(ctx, new_root, copy_existing, cancel, progress)
    finally:
        lock.release()


def _relocate(ctx, new_root: str, copy_existing: bool, cancel: threading.Event | None,
              progress: Callable[[int, int, str], None] | None) -> RelocationResult:
    cancel = cancel or threading.Event()
    s = ctx.settings
    old = Path(s.backup_folder) if s.backup_folder else None
    new = Path(new_root)
    res = RelocationResult()
    same = old is not None and old.resolve() == new.resolve()   # start again in an emptied folder
    if same and copy_existing:
        raise RelocationError("This is the current backup folder, so there is nothing to copy. "
                              "Turn off copying to use it again.")
    if old and not same and (is_within(old, new) or is_within(new, old)):
        raise RelocationError("The new folder cannot be inside the current backup folder (or contain it).")
    from app.services.account_service import AccountService
    account_id = getattr(ctx, "account_id", None)
    if account_id is None and s.apple_id:            # not scoped to one account
        row = ctx.accounts.get_by_identifier(s.apple_id.strip().lower())
        account_id = row["id"] if row else None
    # Two accounts' folders may never be the same or inside each other.
    clash = AccountService(ctx.accounts, None, ctx.paths).check_new_folder(
        str(new), exclude_account=account_id)
    if clash:
        raise RelocationError(clash)
    status = check_destination(str(new), create=True, warn_min_bytes=0, warn_percent=0)
    if not status.usable:
        raise RelocationError(status.message)

    if copy_existing and old and not old.exists():
        raise RelocationError("The current backup folder is not available, so nothing can be copied. "
                              "Connect its drive and try again.")
    if copy_existing and old:
        mine, params = (" AND account_id=?", (account_id,)) if account_id else ("", ())
        rows = ctx.db.query_all("SELECT local_path, sha256, file_size FROM media "
                                "WHERE download_status='completed'" + mine, params)
        needed = sum(r["file_size"] or 0 for r in rows if not _same_size(new, r))
        if status.free_bytes - GB < needed:
            raise RelocationError("There is not enough free space on the new drive.")
        old_layout = LibraryLayout.from_settings(old, s)
        # media first (verified), then everything else in the media folders (XMP sidecars)
        total = len(rows)
        for i, r in enumerate(rows, 1):
            if cancel.is_set():
                res.cancelled = True
                return res
            rel = r["local_path"].replace("\\", "/")
            src, dst = old / rel, new / rel
            if progress:
                progress(i, total, rel)
            try:
                if _same_size(new, r):      # from an earlier, interrupted copy
                    if r["sha256"] and sha256_file(dst, should_cancel=cancel.is_set) != r["sha256"]:
                        raise RelocationError("a different file with this name is already in the "
                                              "new folder")
                    res.skipped += 1
                    continue
                res.bytes_copied += _copy_verified(src, dst, r["sha256"], cancel)
                res.copied += 1
            except InterruptedError:
                res.cancelled = True
                return res
            except (OSError, RelocationError) as exc:
                res.failures.append(f"{rel}: {exc}")
        for base in old_layout.media_dirs():
            for dirpath, _, files in os.walk(base):
                for name in files:
                    if name.lower().endswith(".xmp"):
                        src = Path(dirpath) / name
                        dst = new / src.relative_to(old)
                        if not dst.exists():
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src, dst)
        if res.failures:
            log.error("Relocation incomplete: %d file(s) failed", len(res.failures))
            return res   # do not switch: the old folder stays the active backup

    use_folder(ctx, new, account_id)
    res.switched = True
    log.info("Backup folder changed (copied %d files, %d already present)", res.copied, res.skipped)
    return res
