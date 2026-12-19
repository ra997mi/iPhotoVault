"""The indexer records verified files in batched transactions (one commit per batch, not per file)."""

import threading

import pytest

from app.database.repositories import IntegrityMismatch, MediaRepository
from app.downloader import indexer
from app.downloader.indexer import LibraryIndexer
from app.storage.layout import LibraryLayout

N = 450


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(indexer, "BATCH_SECONDS", 3600)   # batches depend only on the file count
    root = tmp_path / "Backup"
    folder = root / "Photos" / "2024" / "2024-01"
    folder.mkdir(parents=True)
    for i in range(N):
        (folder / f"IMG_{i:05}.JPG").write_bytes(b"\xff\xd8\xff\xe0" + i.to_bytes(4, "big") * 32)
    return LibraryLayout(root)


def commits_during(db, fn):
    seen: list[str] = []
    db.conn.set_trace_callback(lambda sql: seen.append(sql.strip().upper()))
    try:
        result = fn()
    finally:
        db.conn.set_trace_callback(None)
    return result, sum(1 for s in seen if s == "COMMIT")


def test_index_commits_in_batches(db, media, account_id, library):
    res, commits = commits_during(db, lambda: LibraryIndexer(media, library, account_id).run())
    assert res.new_files == N
    assert len(media.completed_for_account(account_id)) == N
    assert commits <= 4          # 3 batches of up to 200 + the missing-file pass


def test_cancel_keeps_verified_files(db, media, account_id, library):
    cancel = threading.Event()

    def progress(rel, n):
        if n >= 250:
            cancel.set()

    res = LibraryIndexer(media, library, account_id).run(cancel=cancel, progress=progress)
    assert res.cancelled
    assert len(media.completed_for_account(account_id)) >= 249


def test_bad_file_does_not_hold_back_its_batch(db, media, account_id, library, monkeypatch):
    """A file that can never be recorded must not keep the healthy files before it uncommitted."""
    idx = LibraryIndexer(media, library, account_id)
    order = [library.relative(p) for p, _ in idx.iter_media_files()]
    bad = order[299]                       # in the second batch of 200
    real = MediaRepository.record_local_file

    def fails_on_bad(self, *a, **kw):
        if kw["local_path"] == bad:
            raise IntegrityMismatch("simulated conflict")
        return real(self, *a, **kw)

    monkeypatch.setattr(MediaRepository, "record_local_file", fails_on_bad)
    with pytest.raises(IntegrityMismatch):
        idx.run()
    done = {r["local_path"] for r in media.completed_for_account(account_id)}
    assert done == set(order[:299])        # everything before the bad file is backed up
    monkeypatch.setattr(MediaRepository, "record_local_file", real)
    LibraryIndexer(media, library, account_id).run()
    assert len(media.completed_for_account(account_id)) == N


def test_backup_folder_that_now_points_elsewhere(db, media, account_id, tmp_path, monkeypatch):
    """The backup folder's real location is worked out again on every run, not remembered."""
    from pathlib import Path
    for name in ("one", "two"):
        folder = tmp_path / name / "Backup" / "Photos" / "2024" / "2024-01"
        folder.mkdir(parents=True)
        (folder / f"IMG_{name}.JPG").write_bytes(b"\xff\xd8\xff\xe0" + name.encode() * 32)
    layout = LibraryLayout(Path("Backup"))     # same setting, different real folder below
    monkeypatch.chdir(tmp_path / "one")
    LibraryIndexer(media, layout, account_id).run()
    monkeypatch.chdir(tmp_path / "two")
    res = LibraryIndexer(media, layout, account_id).run()
    assert res.new_files == 1
