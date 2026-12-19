"""Typed application settings, validated and stored in the SQLite settings table.

Secrets are never settings: the Apple ID password lives in Windows Credential
Manager. Unknown keys are ignored and invalid stored values fall back to their
defaults (with a warning), so a damaged settings row can never stop the app.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

from app.database.repositories import SettingsRepository
from app.security.path_safety import is_absolute_any

log = logging.getLogger(__name__)

# Folder layouts in icloudpd's --folder-structure syntax. icloudpd calls
# structure.format(date) with ONE argument, so each layout must use a single
# placeholder ("{:%Y/%Y-%m}"); "{:%Y}/{:%Y-%m}" would crash icloudpd.
FOLDER_STRUCTURES = {
    "{:%Y/%Y-%m}": "YYYY\\YYYY-MM (recommended)",
    "{:%Y/%m/%d}": "YYYY\\MM\\DD (icloudpd default)",
    "{:%Y/%m}": "YYYY\\MM",
    "{:%Y}": "YYYY",
    "none": "All files in one folder",
}
# icloudpd decides filenames. A YYYY-MM-DD_ prefix is not something it can produce, and
# renaming files afterwards would make it download everything again, so dates are
# expressed through the folder layout instead (see docs/LIMITATIONS.md).
FILE_NAMING = {
    "original": "Original iCloud filename (IMG_1234.HEIC)",
    "original_with_id": "Original filename + short iCloud ID (IMG_1234_AbC12dE.HEIC)",
}
THEMES = {"system", "light", "dark"}
LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
_APPLE_ID = re.compile(r"^([^@\s]+@[^@\s]+\.[^@\s]+|\+?[0-9][0-9 ()-]{6,})$")


class SettingsError(ValueError):
    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))


# Settings that older versions saved and this version no longer has (ignored without a warning).
RETIRED_SETTINGS = frozenset({"concurrent_downloads"})   # icloudpd downloads one file at a time

@dataclass(frozen=True)
class Settings:
    # Account
    apple_id: str = ""
    store_apple_id_password: bool = True
    icloud_domain: str = "com"             # "cn" for accounts in mainland China
    advanced_data_protection: bool = False # request iCloud web access consent at sign-in
    # Storage
    backup_folder: str = ""
    folder_structure: str = "{:%Y/%Y-%m}"
    file_naming: str = "original"
    separate_videos_folder: bool = True
    separate_live_photos_folder: bool = True
    download_live_photos: bool = True
    download_edited_versions: bool = False
    include_hidden_in_backups: bool = True # also back up iCloud's Hidden album into Hidden\
    write_xmp_sidecars: bool = True
    storage_warning_percent: int = 10
    storage_warning_min_gb: int = 20
    # Sync
    auto_sync: bool = True
    sync_interval_minutes: int = 30
    bandwidth_limit_kbps: int = 0          # 0 = unlimited
    connection_timeout_s: int = 30
    download_timeout_s: int = 3600
    max_retries: int = 5
    retry_base_delay_s: int = 60
    duplicate_detection: bool = True
    incremental_until_found: int = 50      # stop a quick scan after N already-saved items
    sync_album_membership: bool = True
    verify_library_days: int = 7           # re-hash the whole library every N days (0 = never)
    # Desktop
    start_with_windows: bool = True
    minimize_to_tray: bool = True
    theme: str = "system"
    notifications_enabled: bool = True
    notify_backup_completed: bool = True
    notify_new_media: bool = False
    notify_problems: bool = True
    check_for_updates: bool = True         # look for a newer release once a day
    log_level: str = "INFO"
    # GUI-only preference: the account the window shows (0 = none chosen yet)
    selected_account_id: int = 0

    # ------------------------------------------------------------ validation
    def validation_errors(self) -> dict[str, str]:
        e: dict[str, str] = {}

        def rng(name: str, lo: int, hi: int) -> None:
            v = getattr(self, name)
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                e[name] = f"must be a whole number from {lo} to {hi}"

        if self.apple_id and not _APPLE_ID.match(self.apple_id.strip()):
            e["apple_id"] = "is not a valid Apple ID (email address or phone number)"
        if self.backup_folder:
            if not is_absolute_any(self.backup_folder):
                e["backup_folder"] = "must be a full path such as E:\\PhotoVault"
            elif any(c in self.backup_folder for c in '<>"|?*'):
                e["backup_folder"] = "contains characters Windows does not allow"
        if self.folder_structure not in FOLDER_STRUCTURES:
            e["folder_structure"] = "is not a supported layout"
        if self.file_naming not in FILE_NAMING:
            e["file_naming"] = "is not a supported naming scheme"
        if self.icloud_domain not in ("com", "cn"):
            e["icloud_domain"] = "must be com or cn"
        if self.theme not in THEMES:
            e["theme"] = "must be system, light or dark"
        if self.log_level not in LOG_LEVELS:
            e["log_level"] = "must be DEBUG, INFO, WARNING or ERROR"
        rng("sync_interval_minutes", 5, 24 * 60)
        rng("bandwidth_limit_kbps", 0, 10_000_000)
        rng("connection_timeout_s", 5, 600)
        rng("download_timeout_s", 60, 24 * 3600)
        rng("max_retries", 0, 50)
        rng("retry_base_delay_s", 5, 3600)
        rng("storage_warning_percent", 1, 50)
        rng("storage_warning_min_gb", 0, 10_000)
        rng("incremental_until_found", 5, 10_000)
        rng("verify_library_days", 0, 365)
        rng("selected_account_id", 0, 2 ** 31)
        for f in fields(self):
            if f.type in ("bool", bool) and not isinstance(getattr(self, f.name), bool):
                e[f.name] = "must be true or false"
        return e

    def validate(self) -> "Settings":
        errors = self.validation_errors()
        if errors:
            raise SettingsError(errors)
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, strict: bool = False) -> "Settings":
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in data.items() if k not in RETIRED_SETTINGS}
        unknown = set(data) - known
        if unknown:
            if strict:
                raise SettingsError({k: "unknown setting" for k in sorted(unknown)})
            log.warning("Ignoring unknown settings: %s", ", ".join(sorted(unknown)))
        candidate = cls(**{k: v for k, v in data.items() if k in known})
        if strict:
            return candidate.validate()
        errors = candidate.validation_errors()
        if errors:
            defaults = cls()
            log.warning("Invalid stored settings reset to defaults: %s", ", ".join(sorted(errors)))
            candidate = replace(candidate, **{k: getattr(defaults, k) for k in errors})
        return candidate


# Settings name -> accounts column, for the fields that belong to one account.
ACCOUNT_FIELDS: dict[str, str] = {
    "apple_id": "account_identifier",
    "backup_folder": "backup_folder",
    "icloud_domain": "icloud_domain",
    "advanced_data_protection": "advanced_data_protection",
    "include_hidden_in_backups": "include_hidden",
    "store_apple_id_password": "store_password",
}
_BOOL_FIELDS = {"advanced_data_protection", "include_hidden_in_backups",
                "store_apple_id_password"}


def effective_settings(base: Settings, account_row) -> Settings:
    """The global settings with one account's own fields swapped in."""
    values = {}
    for name, column in ACCOUNT_FIELDS.items():
        value = account_row[column]
        if name in _BOOL_FIELDS:
            value = bool(value)
        elif value is None:
            # Never inherit another account's value (a backup folder above all).
            value = ""
        values[name] = value
    return replace(base, **values)


def suggested_backup_folder() -> str:
    return "C:\\PhotoVault"


class SettingsService:
    """Loads and saves Settings through the database."""

    def __init__(self, repo: SettingsRepository) -> None:
        self.repo = repo

    def load(self) -> Settings:
        return Settings.from_dict(self.repo.get_all())

    def save(self, settings: Settings) -> Settings:
        settings.validate()
        self.repo.set_many(settings.to_dict())
        return settings

    def update(self, **changes: Any) -> Settings:
        new = replace(self.load(), **changes)
        return self.save(new)

    def export_json(self, path: Path, omit=()) -> None:
        data = {k: v for k, v in self.load().to_dict().items() if k not in set(omit)}
        Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def import_json(self, path: Path) -> Settings:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise SettingsError({"file": "must contain a JSON object"})
        merged = {**self.load().to_dict(), **data}
        return self.save(Settings.from_dict(merged, strict=True))


class ScopedSettingsService:
    """One account's view of the settings: the global settings with that account's own
    fields (ACCOUNT_FIELDS) read from and written to its row in the accounts table."""

    def __init__(self, base: SettingsService, accounts, account_id: int) -> None:
        self.base = base
        self.accounts = accounts
        self.account_id = account_id

    def load(self) -> Settings:
        row = self.accounts.get(self.account_id)
        if row is None:
            raise ValueError(f"Account {self.account_id} no longer exists")
        return effective_settings(self.base.load(), row)

    def save(self, settings: Settings) -> Settings:
        current = self.load()
        changes = {f.name: getattr(settings, f.name) for f in fields(Settings)
                   if getattr(settings, f.name) != getattr(current, f.name)}
        return self.update(**changes)

    def update(self, **changes: Any) -> Settings:
        if "apple_id" in changes:
            # The Apple ID names the account's session files and password entry.
            raise ValueError("an account's Apple ID cannot be changed; add a new account instead")
        replace(self.load(), **changes).validate()
        own = {ACCOUNT_FIELDS[k]: _column_value(k, v) for k, v in changes.items()
               if k in ACCOUNT_FIELDS}
        shared = {k: v for k, v in changes.items() if k not in ACCOUNT_FIELDS}
        with self.accounts.db.transaction():
            if shared:
                self.base.update(**shared)
            if own:
                self.accounts.update_profile(self.account_id, **own)
        return self.load()


def _column_value(name: str, value: Any) -> Any:
    if name in _BOOL_FIELDS:
        return int(value)
    if name == "backup_folder":
        return value or None
    return value
