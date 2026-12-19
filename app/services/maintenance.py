"""Settings > Maintenance: clear the cache, or reset PhotoVault to a fresh install.

Neither ever touches a backup folder, a file in one, or anything in iCloud."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Callable

from app.config import ScopedSettingsService, Settings
from app.workers.locks import FileLock

log = logging.getLogger(__name__)


class BackupRunning(RuntimeError):
    """A backup holds an account's session lock: reset must wait."""


def _cache_dirs(paths) -> list[Path]:
    return [paths.root / "Thumbnails", paths.temp_dir, paths.root / "ViewerProbe"]


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def clear_cache(paths) -> int:
    """Delete thumbnails, temporary files and the viewer test files. Returns bytes freed."""
    freed = 0
    for folder in _cache_dirs(paths):
        if not folder.exists():
            continue
        keep = folder == paths.temp_dir          # a standard folder: empty it, keep it
        children = list(folder.iterdir()) if keep else [folder]
        for child in children:
            try:
                size = _size(child)
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
                freed += size
            except OSError as exc:              # in use: skip it, the rest still goes
                log.warning("Could not remove %s: %s", child, exc)
    return freed


def reset_app(ctx, *, auth_factory: Callable) -> None:
    """Forget every account (records, sessions, saved passwords), restore default settings
    and clear the cache. Refuses, before changing anything, while any backup runs."""
    from app.services.account_service import AccountService
    rows = ctx.accounts.list()
    for row in rows:                             # check every lock first: all or nothing
        probe = FileLock(ctx.for_account(row["id"]).session_dir / ".session.lock")
        if not probe.acquire(0):
            raise BackupRunning(row["account_identifier"])
        probe.release()
    service = AccountService(ctx.accounts, ctx.apple_password_store, ctx=ctx)
    for row in rows:
        service.remove_account(row["id"], auth_factory=auth_factory)
    base = ctx.settings_service
    if isinstance(base, ScopedSettingsService):
        base = base.base
    base.save(Settings())
    clear_cache(ctx.paths)
    log.info("PhotoVault was reset (%d account(s) forgotten)", len(rows))


# What iPhotoVault itself creates in its data folder. Uninstall removes only these; anything
# else a person put there stays (and so does the folder then).
APP_ITEMS = ("Database", "Logs", "Session", "Secrets", "Temp", "Thumbnails", "ViewerSession",
             "ViewerProbe", "window.ini", "window.lock", "worker.lock")


def _default_auth_factory(scoped):
    from app.icloud.auth import AuthService
    return AuthService(session_dir=scoped.session_dir, settings_provider=lambda: scoped.settings,
                       password_store=scoped.apple_password_store)


def remove_app_data(ctx, *, auth_factory: Callable = _default_auth_factory) -> list[str]:
    """For the uninstaller, when the person said yes: forget every account (sign-ins and saved
    passwords leave Credential Manager), then delete iPhotoVault's own files. Closes `ctx`.
    Backup folders are never touched. Returns the names removed."""
    root = ctx.paths.root
    try:
        reset_app(ctx, auth_factory=auth_factory)
    except BackupRunning as exc:
        log.warning("A backup is still running for %s; its records are removed anyway", exc)
    ctx.close()
    _close_log_files(root)
    removed = []
    for name in APP_ITEMS:
        target = root / name
        if target.is_symlink():
            continue                                  # never follow a link out of the folder
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink(missing_ok=True)
        else:
            continue
        if not target.exists():
            removed.append(name)
    try:
        root.rmdir()                                  # only when nothing else is left
    except OSError:
        pass
    return removed


def _close_log_files(root: Path) -> None:
    """Log files inside the data folder are open; Windows cannot delete them until closed."""
    for logger in [logging.getLogger()] + [logging.getLogger(n) for n in logging.root.manager.loggerDict]:
        for h in list(getattr(logger, "handlers", [])):
            name = getattr(h, "baseFilename", None)
            if name and Path(name).resolve().is_relative_to(root.resolve()):
                logger.removeHandler(h)
                h.close()
