"""Versioned schema migrations. Each migration runs in its own transaction.

Before an existing database is upgraded, a consistent copy is written next to
it (photovault.db.pre-v<N>.bak) so a failed upgrade can be rolled back by hand.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app.database.connection import Database, DatabaseError, utc_now

log = logging.getLogger(__name__)


class SchemaTooNewError(DatabaseError):
    """The database was created by a newer PhotoVault version."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


MIGRATIONS: list[Migration] = [
    Migration(1, "initial schema", """
CREATE TABLE accounts (
    id                       INTEGER PRIMARY KEY,
    account_identifier       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    -- Name of the Credential Manager entry. Never the secret itself.
    authentication_reference TEXT,
    auth_status              TEXT NOT NULL DEFAULT 'signed_out'
        CHECK (auth_status IN ('signed_out','authenticating','needs_mfa',
                               'authenticated','expired','failed')),
    created_at               TEXT NOT NULL,
    last_authenticated       TEXT
);

CREATE TABLE media (
    id               INTEGER PRIMARY KEY,
    account_id       INTEGER NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
    icloud_asset_id  TEXT NOT NULL,
    asset_version    TEXT NOT NULL DEFAULT 'original'
        CHECK (asset_version IN ('original','adjusted','alternative',
                                 'live_video','live_video_adjusted')),
    filename         TEXT NOT NULL,
    media_type       TEXT NOT NULL
        CHECK (media_type IN ('photo','video','live_photo_video','raw','other')),
    original_size    INTEGER CHECK (original_size IS NULL OR original_size >= 0),
    file_size        INTEGER CHECK (file_size IS NULL OR file_size >= 0),
    sha256           TEXT CHECK (sha256 IS NULL OR length(sha256) = 64),
    capture_date     TEXT,
    local_path       TEXT,          -- relative to the backup folder
    download_status  TEXT NOT NULL DEFAULT 'pending'
        CHECK (download_status IN ('pending','downloading','verifying','completed',
                                   'failed','missing','skipped')),
    attempts         INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT,
    next_retry_at    TEXT,
    first_seen_at    TEXT NOT NULL,
    last_seen_at     TEXT NOT NULL,
    downloaded_at    TEXT,
    verified_at      TEXT,
    mtime_ns         INTEGER,       -- lets the indexer skip re-hashing unchanged files
    quarantined_path TEXT,          -- where a damaged copy was moved (never deleted)
    UNIQUE (account_id, icloud_asset_id, asset_version),
    -- A file can only be "completed" once it has been hashed and verified.
    CHECK (download_status <> 'completed' OR
           (sha256 IS NOT NULL AND local_path IS NOT NULL AND
            file_size IS NOT NULL AND verified_at IS NOT NULL))
);
CREATE INDEX idx_media_status   ON media(download_status, next_retry_at);
CREATE INDEX idx_media_sha256   ON media(sha256);
CREATE INDEX idx_media_capture  ON media(capture_date);
CREATE UNIQUE INDEX idx_media_local_path ON media(local_path COLLATE NOCASE)
    WHERE local_path IS NOT NULL;

CREATE TABLE albums (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    UNIQUE (account_id, name)
);
CREATE TABLE media_albums (
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    album_id INTEGER NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
    PRIMARY KEY (media_id, album_id)
);

CREATE TABLE sync_jobs (
    id            INTEGER PRIMARY KEY,
    account_id    INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    job_type      TEXT NOT NULL
        CHECK (job_type IN ('full_scan','incremental','retry_failed','rescan','auth',
                            'albums','verify')),
    status        TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','paused','completed','failed','cancelled')),
    created_at    TEXT NOT NULL,
    started_at    TEXT,
    completed_at  TEXT,
    error_message TEXT
);
CREATE INDEX idx_jobs_status ON sync_jobs(status);

CREATE TABLE sync_history (
    id               INTEGER PRIMARY KEY,
    job_id           INTEGER REFERENCES sync_jobs(id) ON DELETE SET NULL,
    started_at       TEXT NOT NULL,
    completed_at     TEXT,
    files_found      INTEGER NOT NULL DEFAULT 0,
    files_downloaded INTEGER NOT NULL DEFAULT 0,
    files_failed     INTEGER NOT NULL DEFAULT 0,
    bytes_downloaded INTEGER NOT NULL DEFAULT 0,
    succeeded        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,     -- JSON
    updated_at TEXT NOT NULL
);

CREATE TABLE sync_events (
    id         INTEGER PRIMARY KEY,
    job_id     INTEGER REFERENCES sync_jobs(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    level      TEXT NOT NULL CHECK (level IN ('info','warning','error')),
    message    TEXT NOT NULL
);
CREATE INDEX idx_events_job ON sync_events(job_id);

-- GUI -> worker commands (the two processes share only this database: no network port).
CREATE TABLE worker_commands (
    id         INTEGER PRIMARY KEY,
    command    TEXT NOT NULL,
    payload    TEXT,
    created_at TEXT NOT NULL,
    taken_at   TEXT,
    done_at    TEXT,
    result     TEXT
);
-- Worker -> GUI status (heartbeat, phase, progress). JSON values.
CREATE TABLE worker_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- iCloud Photos does not report which iPhone uploaded an item. This table is
-- filled from camera metadata (EXIF make/model) in a later milestone.
CREATE TABLE devices (
    id          INTEGER PRIMARY KEY,
    device_name TEXT NOT NULL,
    last_seen   TEXT,
    account_id  INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
    UNIQUE (account_id, device_name)
);
"""),
    Migration(2, "multiple accounts", """
ALTER TABLE accounts ADD COLUMN display_name TEXT;
ALTER TABLE accounts ADD COLUMN backup_folder TEXT;
ALTER TABLE accounts ADD COLUMN icloud_domain TEXT NOT NULL DEFAULT 'com';
ALTER TABLE accounts ADD COLUMN advanced_data_protection INTEGER NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN include_hidden INTEGER NOT NULL DEFAULT 1;
ALTER TABLE accounts ADD COLUMN store_password INTEGER NOT NULL DEFAULT 1;
ALTER TABLE accounts ADD COLUMN position INTEGER NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;
ALTER TABLE accounts ADD COLUMN session_dir TEXT;
-- Two accounts may hold the same relative path (each has its own backup folder).
DROP INDEX idx_media_local_path;
CREATE UNIQUE INDEX idx_media_account_path ON media(account_id, local_path COLLATE NOCASE);
"""),
]

LATEST_VERSION = MIGRATIONS[-1].version


def _ensure_table(db: Database) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)""")


def current_version(db: Database) -> int:
    _ensure_table(db)
    row = db.query_one("SELECT MAX(version) FROM schema_migrations")
    return int(row[0] or 0)


def apply_migrations(db: Database, migrations: list[Migration] | None = None,
                     *, backup: bool = True) -> list[int]:
    migrations = sorted(migrations or MIGRATIONS, key=lambda m: m.version)
    latest = migrations[-1].version
    version = current_version(db)
    if version > latest:
        raise SchemaTooNewError(
            f"Database schema v{version} is newer than this iPhotoVault (v{latest}). "
            "Please update iPhotoVault.")
    pending = [m for m in migrations if m.version > version]
    if not pending:
        return []
    if backup and version > 0 and db.path != ":memory:":
        dest = Path(f"{db.path}.pre-v{pending[0].version}.bak")
        db.backup_to(dest)
        log.info("Database backed up to %s before migration", dest.name)

    applied = []
    for m in pending:
        with db.transaction() as conn:
            for statement in _split_sql(m.sql):
                conn.execute(statement)
            conn.execute("INSERT INTO schema_migrations(version, name, applied_at) VALUES (?,?,?)",
                         (m.version, m.name, utc_now()))
        applied.append(m.version)
        log.info("Applied database migration v%d (%s)", m.version, m.name)
    return applied


def _split_sql(script: str) -> list[str]:
    """Split a migration into statements (executescript would COMMIT our transaction)."""
    statements, buf = [], ""
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buf += line + "\n"
        if stripped.endswith(";") and _complete(buf):
            statements.append(buf.strip())
            buf = ""
    if buf.strip():
        statements.append(buf.strip())
    return statements


def _complete(statement: str) -> bool:
    import sqlite3
    return sqlite3.complete_statement(statement)
