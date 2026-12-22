"""Data access for accounts, media, sync jobs/history and raw settings."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

from app.database.connection import Database, DatabaseError, utc_now
from app.storage.hashing import is_sha256_hex

MEDIA_TYPES = {"photo", "video", "live_photo_video", "raw", "other"}
AUTH_STATUSES = {"signed_out", "authenticating", "needs_mfa", "authenticated", "expired", "failed"}
# Items of iCloud's Hidden album are stored under <backup>\Hidden\ (see LibraryLayout.hidden).
# Fixed SQL, no user input: matches local paths starting with "Hidden\" (either slash).
_HIDDEN_SQL = "lower(substr(replace(m.local_path, '/', '\\'), 1, 7)) = 'hidden\\'"


_NOT_COMPLETED = "('pending','downloading','verifying','failed','missing','skipped')"

# Starts the event of an item that iCloud lists but cannot deliver (see unavailable_items).
UNAVAILABLE_PREFIX = "Not available in iCloud: "
# The same for a file (or folder) in the backup that could not be read (see unreadable_files).
UNREADABLE_PREFIX = "Could not be read: "


class IntegrityMismatch(DatabaseError):
    """Downloaded file does not match what iCloud reported, or conflicts with a verified copy."""


# ---------------------------------------------------------------- accounts
class AccountRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def upsert(self, identifier: str, authentication_reference: str | None = None) -> int:
        identifier = identifier.strip()
        with self.db.transaction() as c:
            row = c.execute("SELECT id FROM accounts WHERE account_identifier = ?",
                            (identifier,)).fetchone()
            if row:
                if authentication_reference is not None:
                    c.execute("UPDATE accounts SET authentication_reference = ? WHERE id = ?",
                              (authentication_reference, row["id"]))
                return int(row["id"])
            cur = c.execute("INSERT INTO accounts(account_identifier, authentication_reference, "
                            "created_at) VALUES (?,?,?)",
                            (identifier, authentication_reference, utc_now()))
            return int(cur.lastrowid)

    def get(self, account_id: int):
        return self.db.query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))

    def get_by_identifier(self, identifier: str):
        return self.db.query_one("SELECT * FROM accounts WHERE account_identifier = ?",
                                 (identifier.strip(),))

    def list(self):
        return self.db.query_all("SELECT * FROM accounts ORDER BY id")

    PROFILE_COLUMNS = frozenset({
        "display_name", "backup_folder", "icloud_domain", "advanced_data_protection",
        "include_hidden", "store_password", "position", "enabled", "session_dir"})

    def update_profile(self, account_id: int, **columns) -> None:
        unknown = set(columns) - self.PROFILE_COLUMNS
        if unknown:
            raise ValueError(f"Unknown account column(s): {', '.join(sorted(unknown))}")
        if not columns:
            return
        assignments = ", ".join(f"{name} = ?" for name in columns)
        with self.db.transaction() as c:
            c.execute(f"UPDATE accounts SET {assignments} WHERE id = ?",
                      (*columns.values(), account_id))

    def configured(self):
        return self.db.query_all("SELECT * FROM accounts WHERE backup_folder IS NOT NULL "
                                 "AND backup_folder <> '' ORDER BY position, id")

    def delete_account_data(self, account_id: int) -> None:
        """Remove the account and everything the database holds for it, in one transaction.
        Never touches the backup folder or any file on disk."""
        with self.db.transaction() as c:
            c.execute("DELETE FROM media_albums WHERE media_id IN "
                      "(SELECT id FROM media WHERE account_id=?) OR album_id IN "
                      "(SELECT id FROM albums WHERE account_id=?)", (account_id, account_id))
            c.execute("DELETE FROM albums WHERE account_id=?", (account_id,))
            c.execute("DELETE FROM media WHERE account_id=?", (account_id,))
            c.execute("DELETE FROM devices WHERE account_id=?", (account_id,))
            jobs = "(SELECT id FROM sync_jobs WHERE account_id=?)"
            c.execute(f"DELETE FROM sync_events WHERE job_id IN {jobs}", (account_id,))
            c.execute(f"DELETE FROM sync_history WHERE job_id IN {jobs}", (account_id,))
            c.execute("DELETE FROM sync_jobs WHERE account_id=?", (account_id,))
            c.execute("DELETE FROM accounts WHERE id=?", (account_id,))

    def set_auth_status(self, account_id: int, status: str) -> None:
        if status not in AUTH_STATUSES:
            raise ValueError(f"Unknown auth status {status}")
        with self.db.transaction() as c:
            if status == "authenticated":
                c.execute("UPDATE accounts SET auth_status = ?, last_authenticated = ? WHERE id = ?",
                          (status, utc_now(), account_id))
            else:
                c.execute("UPDATE accounts SET auth_status = ? WHERE id = ?", (status, account_id))


# ---------------------------------------------------------------- media
@dataclass(frozen=True)
class DiscoveredAsset:
    icloud_asset_id: str
    filename: str
    media_type: str
    original_size: int | None = None
    capture_date: str | None = None
    asset_version: str = "original"


class MediaRepository:
    def __init__(self, db: Database, account_id: int | None = None) -> None:
        """account_id=None: whole database (CLI totals, migration). Otherwise reads are
        filtered to that account."""
        self.db = db
        self.account_id = account_id

    def _scope(self, alias: str = "") -> tuple[str, tuple]:
        """SQL fragment "AND <alias>account_id = ?" and its parameters ("" when unscoped)."""
        if self.account_id is None:
            return "", ()
        return f" AND {alias}account_id = ?", (self.account_id,)

    def upsert_discovered(self, account_id: int, asset: DiscoveredAsset) -> int:
        """Record an asset seen in iCloud. Never downgrades an already-completed item."""
        if asset.media_type not in MEDIA_TYPES:
            raise ValueError(f"Unknown media type {asset.media_type}")
        now = utc_now()
        with self.db.transaction() as c:
            row = c.execute("SELECT id FROM media WHERE account_id=? AND icloud_asset_id=? "
                            "AND asset_version=?",
                            (account_id, asset.icloud_asset_id, asset.asset_version)).fetchone()
            if row:
                c.execute("UPDATE media SET last_seen_at=?, filename=?, "
                          "original_size=COALESCE(?, original_size), "
                          "capture_date=COALESCE(?, capture_date) WHERE id=?",
                          (now, asset.filename, asset.original_size, asset.capture_date, row["id"]))
                return int(row["id"])
            cur = c.execute(
                "INSERT INTO media(account_id, icloud_asset_id, asset_version, filename, media_type,"
                " original_size, capture_date, first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (account_id, asset.icloud_asset_id, asset.asset_version, asset.filename,
                 asset.media_type, asset.original_size, asset.capture_date, now, now))
            return int(cur.lastrowid)

    def get(self, media_id: int):
        return self.db.query_one("SELECT * FROM media WHERE id = ?", (media_id,))

    def mark_completed(self, media_id: int, *, local_path: str, file_size: int, sha256: str) -> None:
        if not is_sha256_hex(sha256):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        with self.db.transaction() as c:
            row = c.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
            if row is None:
                raise KeyError(media_id)
            if row["original_size"] is not None and row["original_size"] != file_size:
                raise IntegrityMismatch(
                    f"Size mismatch for {row['filename']}: iCloud reported {row['original_size']}"
                    f" bytes, downloaded {file_size}")
            if row["download_status"] == "completed" and row["sha256"] != sha256:
                raise IntegrityMismatch(
                    f"{row['filename']} is already backed up with different content; "
                    "refusing to replace a verified original")
            now = utc_now()
            c.execute("UPDATE media SET download_status='completed', local_path=?, file_size=?, "
                      "sha256=?, downloaded_at=COALESCE(downloaded_at, ?), verified_at=?, "
                      "last_error=NULL, next_retry_at=NULL WHERE id=?",
                      (local_path, file_size, sha256, now, now, media_id))

    def mark_missing(self, media_id: int, reason: str = "File missing or damaged on disk") -> None:
        """A completed file failed re-verification. Only call this after confirming the
        backup drive itself is connected, otherwise an unplugged drive would requeue everything."""
        with self.db.transaction() as c:
            c.execute("UPDATE media SET download_status='missing', verified_at=NULL, last_error=? "
                      "WHERE id=?", (reason, media_id))

    def count_missing(self) -> int:
        """Files with a record that are not in the backup now, whatever was tried since."""
        # Home asks every second. The leading + keeps SQLite on the index by status, which holds
        # only these few rows; by account it would read every record.
        scope = "" if self.account_id is None else " AND +account_id = ?"
        row = self.db.query_one(
            "SELECT COUNT(*) FROM media WHERE download_status IN "
            f"{_NOT_COMPLETED}{scope}",
            () if self.account_id is None else (self.account_id,))
        return int(row[0])

    def mark_all_missing(self, media_ids: Iterable[int], reason: str) -> None:
        with self.db.transaction() as c:
            c.executemany("UPDATE media SET download_status='missing', verified_at=NULL, last_error=? "
                          "WHERE id=?", [(reason, i) for i in media_ids])

    def forget_missing(self) -> int:
        """Drop the records of files that are no longer in the backup. Touches no file."""
        scope, p = self._scope()
        with self.db.transaction() as c:
            c.execute("DELETE FROM media_albums WHERE media_id IN "
                      f"(SELECT id FROM media WHERE download_status<>'completed'{scope})", p)
            return c.execute(f"DELETE FROM media WHERE download_status<>'completed'{scope}", p).rowcount

    def not_completed(self):
        # +account_id: see count_missing()
        scope = "" if self.account_id is None else " AND +account_id = ?"
        return self.db.query_all(
            "SELECT filename, local_path, last_error FROM media WHERE download_status IN "
            f"{_NOT_COMPLETED}{scope} ORDER BY local_path",
            () if self.account_id is None else (self.account_id,))

    def saved_since(self, when: str) -> dict[str, str]:
        """File name in lower case -> when it was last checked, for files recorded since then."""
        scope, p = self._scope()
        rows = self.db.query_all(
            "SELECT filename, MAX(verified_at) at FROM media WHERE download_status='completed' "
            f"AND verified_at >= ?{scope} GROUP BY 1", (when, *p))
        return {r["filename"].lower(): r["at"] for r in rows}

    def requeue_missing(self) -> int:
        scope, scope_p = self._scope()
        with self.db.transaction() as c:
            cur = c.execute("UPDATE media SET download_status='pending' "
                            f"WHERE download_status='missing'{scope}", scope_p)
            return cur.rowcount

    def reset_interrupted(self) -> int:
        """Crash recovery: anything left mid-download goes back to the queue."""
        with self.db.transaction() as c:
            cur = c.execute("UPDATE media SET download_status='pending' "
                            "WHERE download_status IN ('downloading','verifying')")
            return cur.rowcount

    def reset_failed(self) -> int:
        """'Retry failed' button: make every failed item due now."""
        scope, scope_p = self._scope()
        with self.db.transaction() as c:
            cur = c.execute("UPDATE media SET download_status='pending', next_retry_at=NULL, "
                            f"attempts=0 WHERE download_status='failed'{scope}", scope_p)
            return cur.rowcount

    def find_by_sha256(self, sha256: str):
        scope, p = self._scope()
        return self.db.query_all(f"SELECT * FROM media WHERE sha256=?{scope} ORDER BY id",
                                 (sha256, *p))

    def counts_by_status(self) -> dict[str, int]:
        scope, p = self._scope()
        rows = self.db.query_all(
            f"SELECT download_status, COUNT(*) n FROM media WHERE 1=1{scope} GROUP BY 1", p)
        return {r["download_status"]: r["n"] for r in rows}

    def counts_by_type(self) -> dict[str, int]:
        scope, p = self._scope()
        rows = self.db.query_all(
            f"SELECT media_type, COUNT(*) n FROM media WHERE 1=1{scope} GROUP BY 1", p)
        return {r["media_type"]: r["n"] for r in rows}

    def bytes_by_type(self) -> dict[str, int]:
        scope, p = self._scope()
        rows = self.db.query_all(
            f"SELECT media_type, COALESCE(SUM(file_size),0) b FROM media "
            f"WHERE download_status='completed'{scope} GROUP BY 1", p)
        return {r["media_type"]: r["b"] for r in rows}

    def completed_name_sizes(self) -> set[tuple[str, int]]:
        """(lower-case file name, size) of every completed file, for the viewer's badges."""
        from app.services.badges import BackupIndex
        scope, p = self._scope()
        rows = self.db.query_all("SELECT local_path, file_size FROM media WHERE "
                                 f"download_status='completed' AND local_path IS NOT NULL{scope}", p)
        return {BackupIndex.key(r["local_path"], r["file_size"]) for r in rows}

    def completed_counts_by_type(self) -> dict[str, int]:
        scope, p = self._scope()
        rows = self.db.query_all(
            f"SELECT media_type, COUNT(*) n FROM media "
            f"WHERE download_status='completed'{scope} GROUP BY 1", p)
        return {r["media_type"]: r["n"] for r in rows}

    def total_bytes_stored(self) -> int:
        scope, p = self._scope()
        row = self.db.query_one(f"SELECT COALESCE(SUM(file_size),0) FROM media "
                                f"WHERE download_status='completed'{scope}", p)
        return int(row[0])

    def completed_files(self):
        scope, p = self._scope()
        return self.db.query_all("SELECT local_path, sha256, file_size FROM media "
                                 f"WHERE download_status='completed'{scope}", p)

    def count_quarantined(self) -> int:
        scope, p = self._scope()
        return self.db.query_one("SELECT COUNT(*) FROM media WHERE quarantined_path IS NOT NULL"
                                 f"{scope}", p)[0]

    def devices(self):
        """The cameras found in the photos, most recently used first."""
        scope, p = self._scope()
        return self.db.query_all(f"SELECT device_name, last_seen FROM devices WHERE 1=1{scope} "
                                 "ORDER BY last_seen DESC", p)

    def duplicate_groups(self) -> list[dict[str, Any]]:
        """Files with identical content (same SHA-256) stored under different asset records."""
        scope, p = self._scope()
        rows = self.db.query_all(
            f"SELECT sha256, COUNT(*) n, GROUP_CONCAT(id) ids, MAX(file_size) size FROM media "
            f"WHERE sha256 IS NOT NULL{scope} GROUP BY sha256 HAVING n > 1 ORDER BY size DESC", p)
        return [{"sha256": r["sha256"], "count": r["n"], "size": r["size"],
                 "media_ids": [int(x) for x in r["ids"].split(",")]} for r in rows]
    # ------------------------------------------------------------ files found on disk
    def get_by_local_path(self, local_path: str):
        scope, p = self._scope()
        return self.db.query_one(
            f"SELECT * FROM media WHERE local_path = ? COLLATE NOCASE{scope}", (local_path, *p))

    def record_local_file(self, account_id: int, *, local_path: str, media_type: str,
                          asset_version: str, file_size: int, mtime_ns: int, sha256: str,
                          capture_date: str | None) -> tuple[int, bool]:
        """Register a verified file written by the download engine. Returns (id, is_new).

        icloudpd does not report Apple's asset IDs, so the record key is the file's
        path inside the backup folder ("path:" + lower-case relative path).
        """
        key = "path:" + local_path.lower()
        name = local_path.replace("/", "\\").rsplit("\\", 1)[-1]
        with self.db.transaction():
            existing = self.db.query_one(
                "SELECT id FROM media WHERE account_id=? AND icloud_asset_id=? AND asset_version=?",
                (account_id, key, asset_version))
            mid = self.upsert_discovered(account_id, DiscoveredAsset(
                key, name, media_type, None, capture_date, asset_version))
            self.mark_completed(mid, local_path=local_path, file_size=file_size, sha256=sha256)
            self.db.execute("UPDATE media SET mtime_ns=?, quarantined_path=NULL WHERE id=?",
                            (mtime_ns, mid))
        return mid, existing is None

    def completed_for_account(self, account_id: int):
        return self.db.query_all("SELECT id, local_path, file_size, mtime_ns, sha256 FROM media "
                                 "WHERE account_id=? AND download_status='completed'", (account_id,))

    def set_quarantined(self, media_id: int, quarantined_path: str, reason: str) -> None:
        with self.db.transaction() as c:
            c.execute("UPDATE media SET download_status='missing', verified_at=NULL, local_path=NULL, "
                      "quarantined_path=?, last_error=? WHERE id=?", (quarantined_path, reason, media_id))

    def search(self, *, text: str = "", media_types: tuple[str, ...] = (), date_from: str | None = None,
               date_to: str | None = None, album: str | None = None, newest_first: bool = True,
               extensions: tuple[str, ...] = (), limit: int = 500, offset: int = 0,
               hidden: bool | None = None, version: str | None = None):
        """hidden=True: only iCloud Hidden-album items (stored under Hidden\\); False: none of
        them; None: everything."""
        sql = ["SELECT m.* FROM media m"]
        params: list = []
        if album:
            sql.append("JOIN media_albums ma ON ma.media_id=m.id JOIN albums a ON a.id=ma.album_id "
                       "AND a.name=?")
            params.append(album)
        scope, scope_p = self._scope("m.")
        sql.append(f"WHERE m.download_status='completed'{scope}")
        params.extend(scope_p)
        if hidden is not None:
            sql.append(f"AND {'' if hidden else 'NOT '}{_HIDDEN_SQL}")
        if text:
            sql.append("AND m.filename LIKE ? ESCAPE '\\'")
            params.append("%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if version:
            sql.append("AND m.asset_version = ?")
            params.append(version)
        if media_types:
            sql.append(f"AND m.media_type IN ({','.join('?' * len(media_types))})")
            params.extend(media_types)
        if extensions:
            sql.append("AND (" + " OR ".join("lower(m.filename) LIKE ?" for _ in extensions) + ")")
            params.extend(f"%{e.lower()}" for e in extensions)
        if date_from:
            sql.append("AND m.capture_date >= ?")
            params.append(date_from)
        if date_to:
            sql.append("AND m.capture_date < ?")
            params.append(date_to)
        sql.append(f"ORDER BY m.capture_date {'DESC' if newest_first else 'ASC'}, m.id LIMIT ? OFFSET ?")
        params += [limit, offset]
        return self.db.query_all(" ".join(sql), params)

    def count_hidden(self) -> int:
        scope, p = self._scope("m.")
        row = self.db.query_one(
            f"SELECT COUNT(*) n FROM media m WHERE m.download_status='completed' "
            f"AND {_HIDDEN_SQL}{scope}", p)
        return int(row["n"]) if row else 0

    def change_marker(self) -> tuple[int, int]:
        """Cheap "has the backed-up library changed?" check for pages that refresh themselves."""
        scope, p = self._scope()
        row = self.db.query_one("SELECT COUNT(*) n, COALESCE(MAX(id), 0) m FROM media "
                                f"WHERE download_status='completed'{scope}", p)
        return int(row["n"]), int(row["m"])

    # ------------------------------------------------------------ albums
    def replace_album_members(self, account_id: int, album_name: str, media_ids: Iterable[int]) -> None:
        with self.db.transaction() as c:
            c.execute("INSERT OR IGNORE INTO albums(account_id, name) VALUES (?,?)",
                      (account_id, album_name))
            album_id = c.execute("SELECT id FROM albums WHERE account_id=? AND name=?",
                                 (account_id, album_name)).fetchone()["id"]
            c.execute("DELETE FROM media_albums WHERE album_id=?", (album_id,))
            c.executemany("INSERT OR IGNORE INTO media_albums(media_id, album_id) VALUES (?,?)",
                          [(m, album_id) for m in set(media_ids)])

    def albums_with_counts(self, account_id: int | None = None):
        account_id = account_id or self.account_id
        where = "WHERE a.account_id=?" if account_id else ""
        return self.db.query_all(
            f"SELECT a.id, a.name, COUNT(ma.media_id) n FROM albums a LEFT JOIN media_albums ma "
            f"ON ma.album_id=a.id {where} GROUP BY a.id ORDER BY a.name",
            (account_id,) if account_id else ())

    def albums_for(self, media_id: int) -> list[str]:
        scope, p = self._scope("a.")
        rows = self.db.query_all("SELECT a.name FROM albums a JOIN media_albums ma "
                                 f"ON ma.album_id=a.id WHERE ma.media_id=?{scope} ORDER BY a.name",
                                 (media_id, *p))
        return [r["name"] for r in rows]


# ---------------------------------------------------------------- sync jobs / history
JOB_TYPES = {"full_scan", "incremental", "retry_failed", "rescan", "auth", "albums", "verify"}
JOB_STATUSES = {"queued", "running", "paused", "completed", "failed", "cancelled"}


class SyncRepository:
    def __init__(self, db: Database, account_id: int | None = None) -> None:
        """account_id=None: all jobs. Otherwise reads see only that account's jobs, and the
        events and history that belong to them."""
        self.db = db
        self.account_id = account_id

    def _jobs_of_account(self, column: str) -> tuple[str, tuple]:
        """SQL fragment limiting <column> (a job id) to this account's jobs."""
        if self.account_id is None:
            return "", ()
        return (f" AND {column} IN (SELECT id FROM sync_jobs WHERE account_id = ?)",
                (self.account_id,))

    def _scope(self) -> tuple[str, tuple]:
        """Fragment for queries on sync_jobs itself."""
        if self.account_id is None:
            return "", ()
        return " AND account_id = ?", (self.account_id,)

    def create_job(self, job_type: str, account_id: int | None = None) -> int:
        if job_type not in JOB_TYPES:
            raise ValueError(job_type)
        with self.db.transaction() as c:
            cur = c.execute("INSERT INTO sync_jobs(account_id, job_type, created_at) VALUES (?,?,?)",
                            (account_id, job_type, utc_now()))
            return int(cur.lastrowid)

    def set_status(self, job_id: int, status: str, error: str | None = None) -> None:
        if status not in JOB_STATUSES:
            raise ValueError(status)
        now = utc_now()
        with self.db.transaction() as c:
            if status == "running":
                c.execute("UPDATE sync_jobs SET status=?, started_at=COALESCE(started_at, ?) "
                          "WHERE id=?", (status, now, job_id))
            elif status in ("completed", "failed", "cancelled"):
                c.execute("UPDATE sync_jobs SET status=?, completed_at=?, error_message=? WHERE id=?",
                          (status, now, error, job_id))
            else:
                c.execute("UPDATE sync_jobs SET status=? WHERE id=?", (status, job_id))

    def abandon_running(self) -> int:
        """Crash recovery: jobs still 'running' although nothing runs are marked failed."""
        scope, p = self._scope()
        with self.db.transaction() as c:
            cur = c.execute("UPDATE sync_jobs SET status='failed', completed_at=?, "
                            "error_message='Interrupted (application closed or crashed)' "
                            f"WHERE status IN ('running','paused'){scope}", (utc_now(), *p))
            return cur.rowcount

    def record_history(self, *, job_id: int | None, started_at: str, completed_at: str | None,
                       files_found: int, files_downloaded: int, files_failed: int,
                       bytes_downloaded: int, succeeded: bool) -> int:
        with self.db.transaction() as c:
            cur = c.execute(
                "INSERT INTO sync_history(job_id, started_at, completed_at, files_found, "
                "files_downloaded, files_failed, bytes_downloaded, succeeded) VALUES (?,?,?,?,?,?,?,?)",
                (job_id, started_at, completed_at, files_found, files_downloaded, files_failed,
                 bytes_downloaded, int(succeeded)))
            return int(cur.lastrowid)

    def add_event(self, job_id: int | None, level: str, message: str) -> None:
        with self.db.transaction() as c:
            c.execute("INSERT INTO sync_events(job_id, created_at, level, message) VALUES (?,?,?,?)",
                      (job_id, utc_now(), level, message[:2000]))

    def events(self, limit: int = 200, job_id: int | None = None):
        scope, p = self._jobs_of_account("job_id")
        if job_id:
            return self.db.query_all(f"SELECT * FROM sync_events WHERE job_id=?{scope} "
                                     "ORDER BY id DESC LIMIT ?", (job_id, *p, limit))
        return self.db.query_all(f"SELECT * FROM sync_events WHERE 1=1{scope} "
                                 "ORDER BY id DESC LIMIT ?", (*p, limit))

    def has_completed(self, job_types: Iterable[str]) -> bool:
        types = list(job_types)
        scope, p = self._scope()
        row = self.db.query_one(f"SELECT 1 FROM sync_jobs WHERE status='completed' AND job_type IN "
                                f"({','.join('?' * len(types))}){scope} LIMIT 1", (*types, *p))
        return row is not None

    def last_completed_of(self, job_type: str):
        scope, p = self._scope()
        return self.db.query_one("SELECT * FROM sync_jobs WHERE status='completed' AND job_type=?"
                                 f"{scope} ORDER BY completed_at DESC LIMIT 1", (job_type, *p))

    def jobs(self, limit: int = 50):
        scope, p = self._scope()
        return self.db.query_all(f"SELECT * FROM sync_jobs WHERE 1=1{scope} "
                                 "ORDER BY id DESC LIMIT ?", (*p, limit))

    def jobs_with_numbers(self, limit: int):
        """The latest jobs, each with what it downloaded."""
        scope, p = self._jobs_of_account("j.id")
        return self.db.query_all(
            "SELECT j.*, h.files_downloaded, h.files_failed, h.bytes_downloaded FROM sync_jobs j "
            f"LEFT JOIN sync_history h ON h.job_id=j.id WHERE 1=1{scope} ORDER BY j.id DESC LIMIT ?",
            (*p, limit))

    def has_gap(self) -> bool:
        """True when a run since the last complete scan was cut short after it had saved
        something, or left files behind. iCloud lists newest first and a quick check stops at
        photos that are already saved, so it would never reach the older ones still missing."""
        scope, p = self._scope()
        full = "('full_scan','rescan','retry_failed')"
        row = self.db.query_one(
            "SELECT 1 FROM sync_jobs j LEFT JOIN sync_history h ON h.job_id=j.id "
            f"WHERE j.job_type IN ('incremental','full_scan','rescan','retry_failed'){scope} "
            "AND j.id > (SELECT COALESCE(MAX(id), 0) FROM sync_jobs WHERE status='completed' "
            f"AND job_type IN {full}{scope}) "
            "AND ((j.status='completed' AND h.files_failed > 0) "
            "OR (j.status IN ('failed','cancelled') AND h.files_downloaded > 0) "
            "OR (j.status='failed' AND h.succeeded=1) "   # a full scan that was only partial
            "OR (j.status='failed' AND h.id IS NULL)) LIMIT 1", (*p, *p))
        return row is not None

    def unavailable_items(self) -> int:
        """Items iCloud lists but could not deliver, since (and in) the last complete scan."""
        scope, p = self._scope()
        row = self.db.query_one(
            "SELECT COUNT(DISTINCT message) FROM sync_events WHERE message LIKE ? AND job_id IN "
            f"(SELECT id FROM sync_jobs WHERE 1=1{scope}) AND job_id >= "
            "(SELECT COALESCE(MAX(id), 0) FROM sync_jobs WHERE status='completed' "
            f"AND job_type IN ('full_scan','rescan','retry_failed'){scope})",
            (UNAVAILABLE_PREFIX + "%", *p, *p))
        return int(row[0])

    def unreadable_files(self) -> int:
        """Files and folders the last finished run could not read."""
        scope, p = self._jobs_of_account("job_id")
        row = self.db.query_one(
            "SELECT COUNT(*) FROM sync_events WHERE message LIKE ? AND job_id = "
            f"(SELECT MAX(job_id) FROM sync_history WHERE succeeded=1{scope})",
            (UNREADABLE_PREFIX + "%", *p))
        return int(row[0])

    def file_problems(self):
        """Events about files that were not saved, oldest first: what went wrong since (and in)
        the last complete scan, and what the last finished run could not read."""
        scope, p = self._scope()
        mine = f"(SELECT id FROM sync_jobs WHERE 1=1{scope})"
        return self.db.query_all(
            f"SELECT message, created_at FROM sync_events WHERE job_id IN {mine} AND ("
            "(level='error' AND job_id >= (SELECT COALESCE(MAX(id), 0) FROM sync_jobs WHERE "
            f"status='completed' AND job_type IN ('full_scan','rescan','retry_failed'){scope})) "
            "OR (message LIKE ? AND job_id = (SELECT MAX(job_id) FROM sync_history WHERE succeeded=1 "
            f"AND job_id IN {mine}))) ORDER BY id",
            (*p, *p, UNREADABLE_PREFIX + "%", *p))

    def last_backup_left_files(self) -> bool:
        """The last backup ran to its end but some files failed."""
        scope, p = self._scope()
        row = self.db.query_one(
            "SELECT j.status, h.files_failed FROM sync_jobs j LEFT JOIN sync_history h ON h.job_id=j.id "
            f"WHERE j.job_type NOT IN ('verify','albums','auth'){scope} ORDER BY j.id DESC LIMIT 1", p)
        return bool(row and row["files_failed"] and row["status"] != "cancelled")

    def request_full_scan(self, account_id: int, reason: str) -> None:
        """Make the next backup a full one (has_gap), also when no worker is running now."""
        self.set_status(self.create_job("full_scan", account_id), "failed", reason)

    def waiting_since(self) -> str | None:
        """When the last successful backup ended; before the first one, when it was first tried."""
        if (last := self.last_successful()) is not None:
            return last["completed_at"]
        scope, p = self._scope()
        return self.db.query_one("SELECT MIN(created_at) FROM sync_jobs WHERE job_type NOT IN "
                                 f"('verify','albums','auth'){scope}", p)[0]

    def last_successful(self):
        """The last run that looked in iCloud: checking the local library or reading albums
        is not a backup."""
        scope, p = self._scope()
        return self.db.query_one(
            "SELECT * FROM sync_history WHERE succeeded=1 AND (job_id IS NULL OR job_id IN "
            f"(SELECT id FROM sync_jobs WHERE job_type NOT IN ('verify','albums','auth'){scope})) "
            + ("" if self.account_id is None else "AND job_id IS NOT NULL ")
            + "ORDER BY completed_at DESC LIMIT 1", p)

# ---------------------------------------------------------------- has anything changed?
def library_marker(conn, account_id: int) -> tuple:
    """Equal for two databases that hold the same files and albums of this account."""
    return (*conn.execute(
        "SELECT COUNT(*), SUM(download_status='completed'), SUM(file_size), MAX(id), MAX(verified_at) "
        "FROM media WHERE account_id=?", (account_id,)).fetchone(),
        *conn.execute(
        "SELECT COUNT(*), SUM(album_id) FROM media_albums WHERE media_id IN "
        "(SELECT id FROM media WHERE account_id=?)", (account_id,)).fetchone())


def records_marker(db: Database) -> tuple:
    """Changes whenever files, backups or their events were added, removed or changed state,
    by any program. Read from the indexes only, so it is cheap enough for every second."""
    return tuple(tuple(row) for sql in (
        "SELECT download_status, COUNT(*), MAX(id) FROM media GROUP BY 1",
        "SELECT status, COUNT(*), MAX(id) FROM sync_jobs GROUP BY 1",
        "SELECT (SELECT MAX(id) FROM sync_history), (SELECT MAX(id) FROM sync_events)")
        for row in db.query_all(sql))


# ---------------------------------------------------------------- settings (raw)
class SettingsRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get_all(self) -> dict[str, Any]:
        out = {}
        for r in self.db.query_all("SELECT key, value FROM settings"):
            try:
                out[r["key"]] = json.loads(r["value"])
            except json.JSONDecodeError:
                continue
        return out

    def set_many(self, values: dict[str, Any]) -> None:
        now = utc_now()
        with self.db.transaction() as c:
            c.executemany(
                "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                [(k, json.dumps(v), now) for k, v in values.items()])

    def delete(self, keys: Iterable[str]) -> None:
        with self.db.transaction() as c:
            c.executemany("DELETE FROM settings WHERE key=?", [(k,) for k in keys])
