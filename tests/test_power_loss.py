"""A record of a verified file is written to the disk at once (synchronous=FULL). The file
itself must be there first, or a power cut leaves a "completed" photo without its content."""

import os

import pytest

from app.database.repositories import MediaRepository
from app.downloader.indexer import LibraryIndexer
from app.storage.layout import LibraryLayout
from tests.test_live_recorder import jpeg, month, recorder


@pytest.fixture
def order(monkeypatch):
    """What reached the disk or the database, in order: ("flushed", file id) / ("recorded", path)."""
    seen = []
    real_sync, real_record = os.fsync, MediaRepository.record_local_file

    def fsync(fd):
        real_sync(fd)
        seen.append(("flushed", os.fstat(fd).st_ino))

    def record(self, account_id, **rec):
        seen.append(("recorded", rec["local_path"]))
        return real_record(self, account_id, **rec)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(MediaRepository, "record_local_file", record)
    return seen


def test_live_recorder_flushes_a_file_before_recording_it(db, media, account_id, tmp_path, order):
    f = jpeg(month(tmp_path) / "IMG_1.JPG")
    before = f.stat().st_mtime_ns
    rec = recorder(db, tmp_path, account_id)
    rec.add(f)
    rec.close()
    assert order == [("flushed", f.stat().st_ino), ("recorded", "Photos\\2025\\2025-01\\IMG_1.JPG")]
    assert f.stat().st_mtime_ns == before


def test_indexer_flushes_a_file_before_recording_it(media, account_id, tmp_path, order):
    f = jpeg(month(tmp_path) / "IMG_1.JPG")
    indexer = LibraryIndexer(media, LibraryLayout(tmp_path / "Backup"), account_id)
    indexer.run()
    assert order == [("flushed", f.stat().st_ino), ("recorded", "Photos\\2025\\2025-01\\IMG_1.JPG")]
    order.clear()
    indexer.run(full_verify=True)                # content unchanged since: nothing to flush
    assert [what for what, _ in order] == ["recorded"]


def test_a_read_only_file_still_counts(media, account_id, tmp_path):
    f = jpeg(month(tmp_path) / "IMG_1.JPG")
    f.chmod(0o444)
    try:
        LibraryIndexer(media, LibraryLayout(tmp_path / "Backup"), account_id).run()
        assert media.counts_by_status() == {"completed": 1}
    finally:
        f.chmod(0o644)
