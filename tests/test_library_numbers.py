"""Home asks for its numbers every second: they are counted again only after a change, and
then always."""

import pytest

from app.database.connection import Database, utc_now
from app.database.repositories import (UNAVAILABLE_PREFIX, AccountRepository, MediaRepository,
                                       SyncRepository)
from app.services.library_numbers import NumbersCache

STATUSES = ("pending", "downloading", "verifying", "completed", "failed", "missing", "skipped")


def add_file(db, account_id, n, status="completed", size=10):
    now = utc_now()
    with db.transaction() as c:
        c.execute("INSERT INTO media(account_id, icloud_asset_id, filename, media_type, file_size, sha256, "
                  "local_path, download_status, first_seen_at, last_seen_at, verified_at) "
                  "VALUES (?,?,?,'photo',?,?,?,?,?,?,?)",
                  (account_id, f"a{n}", f"{n}.HEIC", size, "0" * 64, f"{n}.HEIC", status, now, now, now))


@pytest.fixture
def library(db, account_id):
    for n in range(3):
        add_file(db, account_id, n)
    job = SyncRepository(db).create_job("full_scan", account_id)
    sync = SyncRepository(db, account_id)
    sync.record_history(job_id=job, started_at=utc_now(), completed_at=utc_now(), files_found=3,
                        files_downloaded=3, files_failed=0, bytes_downloaded=30, succeeded=True)
    sync.set_status(job, "completed")
    return db, account_id, job


def test_nothing_is_counted_again_while_nothing_changes(library):
    db, account, _ = library
    cache = NumbersCache(db)
    first = cache.current()[account]
    assert (first.by_type, first.bytes_stored, first.health.kind) == ({"photo": 3}, 30, "good")
    asked = []
    db.conn.set_trace_callback(asked.append)
    assert cache.current()[account] == first
    db.conn.set_trace_callback(None)
    assert not [q for q in asked if "file_size" in q or "sync_events WHERE" in q]


CHANGES = {
    "a new file": (lambda db, a, job: add_file(db, a, 9), lambda n: n.by_type == {"photo": 4} and n.bytes_stored == 40),
    "a file went missing": (lambda db, a, job: MediaRepository(db, a).mark_missing(1),
                            lambda n: n.health.missing == 1 and n.by_type == {"photo": 2}),
    "a backup failed": (lambda db, a, job: SyncRepository(db, a).request_full_scan(a, "why"),
                        lambda n: n.health.text == "Last backup did not finish"),
    "iCloud had no file": (lambda db, a, job: SyncRepository(db, a).add_event(job, "warning", UNAVAILABLE_PREFIX + "x"),
                           lambda n: n.health.text == "1 item could not be saved"),
}


@pytest.mark.parametrize("name", CHANGES)
def test_a_change_by_the_worker_shows_at_once(library, name):
    db, account, job = library
    change, shown = CHANGES[name]
    cache = NumbersCache(db)
    assert not shown(cache.current()[account])
    worker = Database(db.path)
    try:
        change(worker, account, job)
    finally:
        worker.close()
    assert shown(cache.current()[account])


def test_accounts_do_not_mix(library):
    db, account, _ = library
    other = AccountRepository(db).upsert("other@example.com")
    add_file(db, other, 1, size=7)
    now = NumbersCache(db).current()
    assert (now[account].bytes_stored, now[other].bytes_stored) == (30, 7)


def test_every_file_that_is_not_completed_counts_as_missing(library):
    db, account, _ = library
    for n, status in enumerate(STATUSES, 20):
        add_file(db, account, n, status)
    assert MediaRepository(db, account).count_missing() == len(STATUSES) - 1
    assert MediaRepository(db).count_missing() == len(STATUSES) - 1
