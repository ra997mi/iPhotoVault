"""Locations of PhotoVault's own data (not the user's backup folder).

PhotoVault keeps its database, logs and iCloud session files in the user's
profile (%LOCALAPPDATA%\\PhotoVault on Windows). That location is always
present, is protected by the user-profile ACL, and does not disappear when an
external backup drive is unplugged. The backup folder chosen by the user only
holds media (plus a database snapshot copied there after each sync, added in a
later milestone).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from app import APP_NAME

ENV_DATA_DIR = "PHOTOVAULT_DATA_DIR"


def default_data_root() -> Path:
    override = os.environ.get(ENV_DATA_DIR)
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


@dataclass(frozen=True)
class AppPaths:
    root: Path

    @classmethod
    def default(cls) -> "AppPaths":
        return cls(default_data_root())

    @property
    def database_dir(self) -> Path:
        return self.root / "Database"

    @property
    def database_file(self) -> Path:
        return self.database_dir / "photovault.db"

    @property
    def logs_dir(self) -> Path:
        return self.root / "Logs"

    @property
    def session_dir(self) -> Path:
        """icloudpd cookie/session directory. Contains auth tokens - never share."""
        return self.root / "Session"

    @property
    def secrets_dir(self) -> Path:
        """DPAPI-encrypted secret blobs (used only if Credential Manager is unavailable)."""
        return self.root / "Secrets"

    @property
    def temp_dir(self) -> Path:
        return self.root / "Temp"

    def all_dirs(self) -> list[Path]:
        return [self.root, self.database_dir, self.logs_dir, self.session_dir,
                self.secrets_dir, self.temp_dir]

    def ensure(self) -> "AppPaths":
        for d in self.all_dirs():
            d.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            # On Windows the per-user profile ACL already restricts access.
            for d in (self.session_dir, self.secrets_dir):
                os.chmod(d, 0o700)
        return self
