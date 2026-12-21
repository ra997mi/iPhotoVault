"""Apple ID account records and the stored password.

The database holds only the Apple ID and a reference to its Credential Manager
entry. The password goes into Credential Manager under icloudpd's own service
name, where icloudpd reads it with `--password-provider keyring`.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Callable

from app.config import ScopedSettingsService
from app.database.repositories import AccountRepository, MediaRepository
from app.security.path_safety import is_absolute_any
from app.security.credentials import (CredentialError, CredentialStore, apple_id_reference,
                                      apple_id_secret_name, normalize_apple_id)
from app.storage.disk import DestinationState, check_destination
from app.storage.layout import LibraryLayout
from app.workers.locks import FileLock

log = logging.getLogger(__name__)



def needs_sign_in(row) -> bool:
    """True when a backup of this account could only fail: it must sign in first. (An account
    from before accounts were tracked may hold a session although its record says nothing.)"""
    return row is not None and (row["auth_status"] in ("expired", "failed", "needs_mfa") or (
        row["auth_status"] == "signed_out" and row["session_dir"] is not None))


def local_drives() -> dict[str, int]:
    """Fixed local drives (not USB sticks, network or CD) and their free bytes."""
    import shutil
    import sys
    drives: dict[str, int] = {}
    if sys.platform != "win32":
        return drives
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(26):
        if mask & (1 << i):
            root = f"{chr(65 + i)}:\\"
            if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:      # DRIVE_FIXED
                try:
                    drives[root] = shutil.disk_usage(root).free
                except OSError:
                    continue
    return drives


def suggest_backup_folder(name: str, drives: dict[str, int] | None = None) -> str:
    """<drive with the most free space>\\iPhotoVault\\<name>, e.g. E:\\iPhotoVault\\Sara."""
    drives = local_drives() if drives is None else drives
    root = max(drives, key=lambda d: drives[d]) if drives else "C:\\"
    safe = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).strip(" .")
    return f"{root.rstrip(chr(92))}\\iPhotoVault\\{safe or 'Backup'}"

class AccountService:
    def __init__(self, accounts: AccountRepository, store: CredentialStore | None,
                 paths=None, *, ctx=None) -> None:
        """ctx: the unscoped AppContext; needed to add and remove accounts."""
        self.accounts = accounts
        self.store = store
        self.ctx = ctx
        self.paths = paths or (ctx.paths if ctx is not None else None)

    def _require_store(self) -> CredentialStore:
        if self.store is None:
            raise CredentialError(
                "Windows Credential Manager is not available, so iPhotoVault cannot keep your "
                "Apple ID password safely on this PC")
        return self.store

    def register_account(self, apple_id: str) -> int:
        return self.accounts.upsert(normalize_apple_id(apple_id), apple_id_reference(apple_id))

    def save_password(self, apple_id: str, password: str) -> int:
        store = self._require_store()
        account_id = self.register_account(apple_id)
        store.set_secret(apple_id_secret_name(apple_id), password)
        log.info("Saved password for %s in %s", apple_id, store.backend_name)
        return account_id

    def get_password(self, apple_id: str) -> str | None:
        return self._require_store().get_secret(apple_id_secret_name(apple_id))

    def has_password(self, apple_id: str) -> bool:
        try:
            return self.get_password(apple_id) is not None
        except Exception:
            return False

    def forget_password(self, apple_id: str) -> bool:
        removed = self._require_store().delete_secret(apple_id_secret_name(apple_id))
        row = self.accounts.get_by_identifier(apple_id)
        if row:
            self.accounts.set_auth_status(row["id"], "signed_out")
        return removed

    # ------------------------------------------------------------ add / remove
    def check_new_folder(self, folder: str, exclude_account: int | None = None) -> str | None:
        """An error message if `folder` cannot be an account's backup folder, else None.
        exclude_account: an existing account whose own folder is being changed."""
        if not folder or not is_absolute_any(folder):
            return "Choose a full folder path, such as E:\\PhotoVault."
        new = _norm(folder)
        if self.paths is not None:
            app_data = _norm(str(self.paths.root))
            if new == app_data or _is_inside(new, app_data) or _is_inside(app_data, new):
                return "That folder is iPhotoVault's own data folder (or contains it). " \
                       "Choose a different place for the backup."
        for row in self.accounts.configured():
            if row["id"] == exclude_account:
                continue
            other = _norm(row["backup_folder"])
            who = row["display_name"] or row["account_identifier"]
            if new == other:
                return f"That folder is already used by {who}."
            if _is_inside(new, other):
                return f"That folder is inside the backup folder of {who}."
            if _is_inside(other, new):
                return f"That folder contains the backup folder of {who}."
        foreign = self._foreign_media(Path(folder), exclude_account)
        if foreign:
            return (f"That folder already holds other photos or videos (in {foreign}), which would get "
                    "mixed with the backup. Choose or create an empty folder, such as "
                    f"{Path(folder) / 'iPhotoVault'}.")
        status = check_destination(folder, create=True)
        if status.state in (DestinationState.NOT_WRITABLE, DestinationState.MISSING,
                            DestinationState.NOT_A_DIRECTORY):
            return status.message
        return None

    def _foreign_media(self, folder: Path, account: int | None) -> str | None:
        """The name of a media folder in `folder` with files that are not from an iPhotoVault
        backup (which has a Database folder) nor from an interrupted copy of this account's."""
        layout = LibraryLayout(folder)
        if layout.database_snapshot_dir.is_dir():
            return None
        known: set[str] | None = None
        for base in layout.scan_dirs():
            for dirpath, _, names in os.walk(base):
                for name in names:
                    path = Path(dirpath) / name
                    if not layout.classify(path):
                        continue
                    if known is None:
                        rows = MediaRepository(self.accounts.db, account).completed_for_account(account) \
                            if account is not None else []
                        known = {r["local_path"].lower() for r in rows}
                    if str(path.relative_to(folder)).lower() not in known:
                        return str(base.relative_to(folder))
        return None

    def _backup_inside(self, folder: Path) -> bool:
        base = _norm(str(folder))
        for row in self.accounts.configured():
            other = _norm(row["backup_folder"])
            if other == base or _is_inside(other, base):
                return True
        return False

    def add_account(self, apple_id: str, display_name: str, backup_folder: str) -> int:
        if self.paths is None:
            raise RuntimeError("AccountService needs paths to add an account")
        apple_id = normalize_apple_id(apple_id)
        existing = self.accounts.get_by_identifier(apple_id)
        if existing is not None and existing["backup_folder"]:
            raise ValueError(f"{apple_id} is already added")
        error = self.check_new_folder(backup_folder)
        if error:
            raise ValueError(error)
        account_id = self.accounts.upsert(apple_id, apple_id_reference(apple_id))
        profile = {}
        if existing is None:             # a saved account keeps its session folder (its sign-in)
            session_dir = self.paths.session_dir / "accounts" / str(account_id)
            session_dir.mkdir(parents=True, exist_ok=True)
            profile["session_dir"] = str(session_dir)
        position = max((r["position"] or 0 for r in self.accounts.list()), default=-1) + 1
        self.accounts.update_profile(account_id, display_name=display_name.strip() or None,
                                     backup_folder=backup_folder, position=position,
                                     enabled=0,   # automatic backups: off until the user turns them on
                                     **profile)
        return account_id

    def remove_account(self, account_id: int, *, auth_factory: Callable) -> None:
        """Forget an account: its session, saved password and database records.
        Never touches the backup folder or any file in it."""
        if self.ctx is None:
            raise RuntimeError("AccountService needs a context to remove an account")
        row = self.accounts.get(account_id)
        if row is None:
            return
        apple_id = row["account_identifier"]
        scoped = self.ctx.for_account(account_id)
        auth = auth_factory(scoped)
        # A backup holds this lock for its whole run.
        probe = FileLock(scoped.session_dir / ".session.lock")
        if not probe.acquire(0):
            raise RuntimeError("backup running")
        probe.release()
        own_folder = row["session_dir"] is not None
        # A full sign-out empties the folder; never do that if backup files could be in it.
        safe_to_wipe = own_folder and not self._backup_inside(scoped.session_dir)
        auth.sign_out(apple_id, forget_password=True, only_own_files=not safe_to_wipe)
        from app.icloud.viewer import forget_viewer_session
        forget_viewer_session(self.paths, account_id)
        if own_folder:
            if safe_to_wipe:
                _remove_session_folder(self.paths.session_dir / "accounts", scoped.session_dir)
            else:
                log.warning("Left %s in place: a backup folder lies inside it", scoped.session_dir)
        # The global settings must stop naming this account, or it would be adopted again.
        base = self.ctx.settings_service
        if isinstance(base, ScopedSettingsService):
            base = base.base
        current = base.load()
        clear = {}
        if normalize_apple_id(current.apple_id or "") == normalize_apple_id(apple_id):
            clear.update(apple_id="", backup_folder="")
        elif row["backup_folder"] and current.backup_folder and \
                _norm(current.backup_folder) == _norm(row["backup_folder"]):
            clear["backup_folder"] = ""
        if current.selected_account_id == account_id:
            clear["selected_account_id"] = 0
        if clear:
            base.update(**clear)
        self.accounts.delete_account_data(account_id)


def _norm(folder: str) -> str:
    try:
        resolved = str(Path(folder).resolve())
    except OSError:
        resolved = os.path.abspath(folder)
    return os.path.normcase(resolved).rstrip("\\/")


def _is_inside(child: str, parent: str) -> bool:
    return child.startswith(parent + os.sep)


def folders_overlap(a: str, b: str) -> bool:
    """True if two folders are the same or one lies inside the other. Touches no files."""
    a, b = _norm(a), _norm(b)
    return a == b or _is_inside(a, b) or _is_inside(b, a)


def _remove_session_folder(accounts_root: Path, folder: Path) -> None:
    """Delete an account's own session folder, only if it lies under accounts\\."""
    if _is_inside(_norm(str(folder)), _norm(str(accounts_root))):
        shutil.rmtree(folder, ignore_errors=True)
