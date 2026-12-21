"""Application bootstrap shared by the GUI, the background worker and the CLI.

Creates folders, configures logging, opens and migrates the database, loads
settings, opens the credential store and performs crash recovery.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.config import ScopedSettingsService, Settings, SettingsService
from app.database.connection import Database
from app.database.migrations import apply_migrations
from app.database.repositories import (AccountRepository, MediaRepository, SettingsRepository,
                                       SyncRepository)
from app.logging_setup import configure_logging
from app.paths import AppPaths
from app.security.credentials import CredentialStore, create_default_store

log = logging.getLogger(__name__)


def session_dir_for(paths: AppPaths, account_row) -> Path:
    """The account's icloudpd session folder; NULL means the legacy shared folder."""
    stored = account_row["session_dir"]
    return Path(stored) if stored else paths.session_dir


@dataclass
class AppContext:
    paths: AppPaths
    db: Database
    settings_service: SettingsService
    accounts: AccountRepository
    media: MediaRepository
    sync: SyncRepository
    credentials: CredentialStore | None
    credential_error: str | None = None
    apple_password_store: CredentialStore | None = None
    recovered: dict[str, int] = field(default_factory=dict)
    session_dir: Path | None = None      # None: paths.session_dir
    account_id: int | None = None        # None: not scoped to one account

    def __post_init__(self) -> None:
        if self.session_dir is None:
            self.session_dir = self.paths.session_dir

    @property
    def settings(self) -> Settings:
        return self.settings_service.load()

    def for_account(self, account_id: int) -> "AppContext":
        """A view of this context for one account: its effective settings, its media and
        jobs, and its session folder. Shares this context's database connection."""
        row = self.accounts.get(account_id)
        if row is None:
            raise ValueError(f"Unknown account {account_id}")
        base = self.settings_service
        if isinstance(base, ScopedSettingsService):
            base = base.base
        session_dir = session_dir_for(self.paths, row)
        session_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            os.chmod(session_dir, 0o700)   # holds auth tokens, like paths.session_dir
        return AppContext(paths=self.paths, db=self.db,
                          settings_service=ScopedSettingsService(base, self.accounts, account_id),
                          accounts=self.accounts, media=MediaRepository(self.db, account_id),
                          sync=SyncRepository(self.db, account_id), credentials=self.credentials,
                          credential_error=self.credential_error,
                          apple_password_store=self.apple_password_store,
                          recovered=self.recovered, session_dir=session_dir,
                          account_id=account_id)

    def clone_for_thread(self) -> "AppContext":
        """A context with its own database connection, for use on another thread.
        A context scoped to one account stays scoped to it."""
        db = Database(self.paths.database_file)
        clone = AppContext(paths=self.paths, db=db,
                           settings_service=SettingsService(SettingsRepository(db)),
                           accounts=AccountRepository(db), media=MediaRepository(db),
                           sync=SyncRepository(db), credentials=self.credentials,
                           credential_error=self.credential_error,
                           apple_password_store=self.apple_password_store)
        if self.account_id is None:
            return clone
        try:
            return clone.for_account(self.account_id)
        except BaseException:
            clone.close()
            raise

    def close(self) -> None:
        self.db.close()


def adopt_current_account(ctx: AppContext) -> int | None:
    """Give the account in Settings its own profile row (upgrade from one account).

    The first account keeps the legacy session folder (session_dir stays NULL). Two
    accounts never share a backup folder or a session folder: when another account already
    uses the global backup folder (or one inside or around it), the folder is left unset;
    when another account uses the legacy session folder, this one gets its own.
    Creates no folders. Idempotent."""
    from app.services.account_service import folders_overlap
    settings = ctx.settings_service.load()
    apple_id = settings.apple_id.strip()
    if not apple_id:
        return None
    account_id = ctx.accounts.upsert(apple_id)
    row = ctx.accounts.get(account_id)
    if row["backup_folder"]:
        return account_id
    others = [r for r in ctx.accounts.configured() if r["id"] != account_id]
    folder = settings.backup_folder or None
    if folder and any(folders_overlap(folder, r["backup_folder"]) for r in others):
        log.warning("Account %s: backup folder not adopted - another account uses it", account_id)
        folder = None
    session_dir = row["session_dir"]
    if session_dir is None and any(r["session_dir"] is None for r in others):
        session_dir = str(ctx.paths.session_dir / "accounts" / str(account_id))
    ctx.accounts.update_profile(
        account_id,
        backup_folder=folder,
        session_dir=session_dir,
        icloud_domain=settings.icloud_domain,
        advanced_data_protection=int(settings.advanced_data_protection),
        include_hidden=int(settings.include_hidden_in_backups),
        store_password=int(settings.store_apple_id_password))
    return account_id


def bootstrap(paths: AppPaths | None = None, *, credentials: CredentialStore | None = None,
              apple_password_store: CredentialStore | None = None,
              console_logging: bool = True, log_file: str = "photovault.log") -> AppContext:
    paths = (paths or AppPaths.default()).ensure()
    configure_logging(paths.logs_dir, console=console_logging, filename=log_file)
    db = Database(paths.database_file)
    apply_migrations(db)

    settings_service = SettingsService(SettingsRepository(db))
    settings = settings_service.load()
    logging.getLogger().setLevel(settings.log_level)

    cred_error = None
    if credentials is None:
        try:
            credentials = create_default_store(paths.secrets_dir)
        except Exception as exc:
            cred_error = str(exc)
            log.error("Secure credential storage unavailable: %s", exc)

    if apple_password_store is None:
        # Tests pass an in-memory store as `credentials`; reuse it for the Apple ID too.
        from app.security.credentials import MemoryCredentialStore, create_apple_password_store
        apple_password_store = (credentials if isinstance(credentials, MemoryCredentialStore)
                                else create_apple_password_store())

    media, sync = MediaRepository(db), SyncRepository(db)
    from app.workers.ipc import WorkerClient
    recovered = {"media_requeued": 0, "jobs_abandoned": 0}
    if not WorkerClient(db).is_alive():     # a running worker's backup is not an interrupted one
        recovered = {"media_requeued": media.reset_interrupted(),
                     "jobs_abandoned": sync.abandon_running()}
    if any(recovered.values()):
        log.info("Recovered after unclean shutdown: %s", recovered)

    ctx = AppContext(paths=paths, db=db, settings_service=settings_service,
                     accounts=AccountRepository(db), media=media, sync=sync,
                     credentials=credentials, credential_error=cred_error, recovered=recovered,
                     apple_password_store=apple_password_store)
    adopt_current_account(ctx)
    return ctx
