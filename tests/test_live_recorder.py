"""The live recorder verifies and records files while icloudpd is still downloading."""

import threading
import time
from pathlib import Path

from app.downloader import live_recorder
from app.downloader.indexer import LibraryIndexer
from app.downloader.live_recorder import LiveRecorder
from app.storage.layout import LibraryLayout


def jpeg(path: Path, payload: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff\xe0" + payload * 64)
    return path


def month(tmp_path) -> Path:
    return tmp_path / "Backup" / "Photos" / "2025" / "2025-01"


def recorder(db, tmp_path, account_id, cancel=None) -> LiveRecorder:
    rec = LiveRecorder(Path(db.path), LibraryLayout(tmp_path / "Backup"), account_id, cancel)
    rec.start()
    return rec


def test_records_added_files(db, media, account_id, tmp_path):
    rec = recorder(db, tmp_path, account_id)
    for i in range(3):
        rec.add(jpeg(month(tmp_path) / f"IMG_{i}.JPG", bytes([i + 1])))
    rec.close()
    assert len(media.completed_for_account(account_id)) == 3
    assert rec.recorded == 3


def test_skips_truncated_and_foreign_paths(db, media, account_id, tmp_path):
    rec = recorder(db, tmp_path, account_id)
    rec.add("E:\\x\\...\\IMG.JPG")
    rec.add(jpeg(tmp_path / "Elsewhere" / "IMG_9.JPG"))
    rec.close()
    assert media.completed_for_account(account_id) == []


def test_invalid_file_is_not_recorded_or_moved(db, media, account_id, tmp_path):
    bad = month(tmp_path) / "IMG_BAD.JPG"
    bad.parent.mkdir(parents=True)
    bad.write_text("not a picture")
    rec = recorder(db, tmp_path, account_id)
    rec.add(bad)
    rec.close()
    assert media.completed_for_account(account_id) == []
    assert bad.exists()


def test_changed_completed_file_left_for_indexer(db, media, account_id, tmp_path):
    f = jpeg(month(tmp_path) / "IMG_1.JPG", b"a")
    LibraryIndexer(media, LibraryLayout(tmp_path / "Backup"), account_id).run()
    before = media.get_by_local_path("Photos\\2025\\2025-01\\IMG_1.JPG")["sha256"]
    jpeg(f, b"b")
    rec = recorder(db, tmp_path, account_id)
    rec.add(f)
    rec.close()
    assert media.get_by_local_path("Photos\\2025\\2025-01\\IMG_1.JPG")["sha256"] == before
    assert not (tmp_path / "Backup" / "Quarantine").exists()


def test_stop_interrupts_hash(db, account_id, tmp_path, monkeypatch):
    started = threading.Event()

    def slow_hash(path, *, should_cancel=None, progress=None):
        started.set()
        while not should_cancel():
            time.sleep(0.01)
        raise InterruptedError

    monkeypatch.setattr(live_recorder, "sha256_file", slow_hash)
    cancel = threading.Event()
    rec = recorder(db, tmp_path, account_id, cancel)
    rec.add(jpeg(month(tmp_path) / "IMG_1.JPG"))
    assert started.wait(5)
    cancel.set()
    rec.close(timeout=5)
    assert not rec.thread.is_alive()


def icloudpd_shortened(path: str, length: int = 96) -> str:
    """icloudpd 1.36.2 string_helpers.truncate_middle, as used in its "Downloaded" lines."""
    if len(path) <= length:
        return path
    end = length // 2 - 2
    return f"{path[:length - end - 4]}...{path[-end:]}"


def test_expands_shortened_path(db, media, account_id, tmp_path):
    deep = tmp_path / ("a-long-folder-name-" * 4) / "Backup"
    f = jpeg(deep / "Photos" / "2025" / "2025-01" / "IMG_1234.JPG")
    shown = icloudpd_shortened(str(f))
    assert "..." in shown
    rec = LiveRecorder(Path(db.path), LibraryLayout(deep), account_id)
    rec.start()
    rec.add(shown)
    rec.close()
    assert rec.recorded == 1


def test_same_path_in_another_account_is_still_recorded(db, media, account_id, tmp_path):
    """IMG_0001 is common: Dad's completed record must not hide Sara's file."""
    from app.database.repositories import AccountRepository
    dad = AccountRepository(db).upsert("dad@example.com")
    jpeg(tmp_path / "DadBackup" / "Photos" / "2025" / "2025-01" / "IMG_1.JPG", b"d")
    LibraryIndexer(media, LibraryLayout(tmp_path / "DadBackup"), dad).run()
    rec = recorder(db, tmp_path, account_id)
    rec.add(jpeg(month(tmp_path) / "IMG_1.JPG", b"s"))
    rec.close()
    assert len(media.completed_for_account(account_id)) == 1
    assert rec.recorded == 1
