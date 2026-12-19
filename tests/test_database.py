import sqlite3

import pytest

from app.database.connection import Database, DatabaseError, DatabaseLockedError
from app.database.migrations import (LATEST_VERSION, MIGRATIONS, Migration, SchemaTooNewError,
                                     apply_migrations, current_version)

EXPECTED_TABLES = {"accounts", "media", "albums", "media_albums", "sync_jobs", "sync_history",
                   "settings", "devices", "schema_migrations"}


def tables(db):
    return {r[0] for r in db.query_all("SELECT name FROM sqlite_master WHERE type='table'")}


def test_fresh_database_has_all_tables(db):
    assert EXPECTED_TABLES <= tables(db)
    assert current_version(db) == LATEST_VERSION


def test_migrations_are_idempotent(db):
    assert apply_migrations(db) == []


def test_pragmas(db):
    assert db.query_one("PRAGMA foreign_keys")[0] == 1
    assert db.query_one("PRAGMA journal_mode")[0].lower() == "wal"
    assert db.integrity_ok()


def test_schema_too_new_is_refused(db):
    db.execute("INSERT INTO schema_migrations VALUES (999, 'future', 'x')")
    with pytest.raises(SchemaTooNewError):
        apply_migrations(db)


def test_backup_created_before_upgrading_existing_db(tmp_path):
    path = tmp_path / "pv.db"
    d = Database(path)
    apply_migrations(d)
    extra = MIGRATIONS + [Migration(LATEST_VERSION + 1, "add col",
                                    "ALTER TABLE devices ADD COLUMN model TEXT;")]
    assert apply_migrations(d, extra) == [LATEST_VERSION + 1]
    assert (tmp_path / f"pv.db.pre-v{LATEST_VERSION + 1}.bak").exists()
    d.close()


def test_failed_migration_rolls_back(db):
    bad = MIGRATIONS + [Migration(LATEST_VERSION + 1, "broken",
                                  "CREATE TABLE t_ok(x);\nTHIS IS NOT SQL;")]
    with pytest.raises(sqlite3.OperationalError):
        apply_migrations(db, bad, backup=False)
    assert "t_ok" not in tables(db)
    assert current_version(db) == LATEST_VERSION


def test_transaction_rollback(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            c.execute("INSERT INTO settings VALUES ('k', '1', 'now')")
            raise RuntimeError
    assert db.query_one("SELECT COUNT(*) FROM settings")[0] == 0


def test_nested_transaction_savepoint(db):
    with db.transaction() as c:
        c.execute("INSERT INTO settings VALUES ('outer', '1', 'now')")
        with pytest.raises(ValueError):
            with db.transaction() as c2:
                c2.execute("INSERT INTO settings VALUES ('inner', '1', 'now')")
                raise ValueError
    keys = {r[0] for r in db.query_all("SELECT key FROM settings")}
    assert keys == {"outer"}


def test_completed_requires_verification_at_db_level(db, account_id):
    db.execute("INSERT INTO media(account_id, icloud_asset_id, filename, media_type, "
               "first_seen_at, last_seen_at) VALUES (?, 'A', 'IMG.HEIC', 'photo', 'n', 'n')",
               (account_id,))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE media SET download_status='completed'")


def test_foreign_keys_enforced(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO media(account_id, icloud_asset_id, filename, media_type, "
                   "first_seen_at, last_seen_at) VALUES (999, 'A', 'x', 'photo', 'n', 'n')")


def test_locked_database_reports_clearly(tmp_path):
    path = tmp_path / "lock.db"
    a = Database(path)
    apply_migrations(a)
    b = Database(path, busy_timeout_ms=50)
    a.conn.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(DatabaseLockedError):
            with b.transaction():
                pass
    finally:
        a.conn.execute("ROLLBACK")
        a.close()
        b.close()


def test_cross_thread_use_is_refused(db):
    import threading
    errors = []

    def worker():
        try:
            with db.transaction():
                pass
        except DatabaseError as exc:
            errors.append(exc)

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert errors


def test_backup_to_makes_consistent_copy(db, tmp_path, account_id):
    dest = tmp_path / "snap" / "copy.db"
    db.backup_to(dest)
    copy = Database(dest)
    assert copy.query_one("SELECT COUNT(*) FROM accounts")[0] == 1
    copy.close()
