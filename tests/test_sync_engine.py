import json
import os
import threading
import time
from pathlib import Path

import pytest

from app.paths import AppPaths
from app.services.app_context import bootstrap
from app.services.errors import Outcome
from app.services.sync_engine import SyncEngine, SyncMode
from app.storage.hashing import sha256_file


@pytest.fixture
def ctx(tmp_path, memory_store, fake_cloud):
    c = bootstrap(AppPaths(tmp_path / "pvdata"), credentials=memory_store, console_logging=False)
    backup = tmp_path / "Backup"
    c.settings_service.update(apple_id="me@example.com", backup_folder=str(backup),
                              storage_warning_min_gb=0, storage_warning_percent=1)
    c.backup = backup
    yield c
    c.close()


def library(fake_cloud):
    fake_cloud.add("IMG_0001.HEIC", "2024-03-02T10:00:00", size=3000, albums=["Holiday"], live=True)
    fake_cloud.add("IMG_0002.JPG", "2025-06-01T09:00:00", size=2000, albums=["Holiday", "Family"])
    fake_cloud.add("IMG_0003.MOV", "2025-06-02T09:00:00", type="video", size=5000)
    fake_cloud.add("IMG_0004.DNG", "2026-01-05T09:00:00", size=4000)


def run(ctx, fake_cloud, mode=SyncMode.INCREMENTAL, cancel=None, progress=None):
    return SyncEngine(ctx, engine=fake_cloud.engine, on_progress=progress).run(mode, cancel)


def test_first_backup_downloads_everything_and_verifies(ctx, fake_cloud):
    library(fake_cloud)
    res = run(ctx, fake_cloud)
    assert res.mode == SyncMode.FULL          # first run is always a full scan
    assert res.outcome == Outcome.SUCCESS, res.errors
    assert res.files_downloaded == 5          # 4 assets + 1 Live Photo video
    b = ctx.backup
    assert (b / "Photos" / "2024" / "2024-03" / "IMG_0001.HEIC").exists()
    assert (b / "LivePhotos" / "2024" / "2024-03" / "IMG_0001_HEVC.MOV").exists()
    assert (b / "Videos" / "2025" / "2025-06" / "IMG_0003.MOV").exists()
    counts = ctx.media.counts_by_status()
    assert counts == {"completed": 5}
    types = ctx.media.counts_by_type()
    assert types == {"photo": 2, "live_photo_video": 1, "video": 1, "raw": 1}
    row = ctx.media.get_by_local_path("Photos\\2025\\2025-06\\IMG_0002.JPG")
    assert row["sha256"] == sha256_file(b / "Photos" / "2025" / "2025-06" / "IMG_0002.JPG")
    assert not list(b.rglob("*.pvpart"))
    assert (b / "Database" / "photovault.db").exists()


def test_album_membership(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    albums = {r["name"]: r["n"] for r in ctx.media.albums_with_counts()}
    assert albums == {"Family": 1, "Holiday": 3}   # Holiday includes the Live Photo video
    row = ctx.media.get_by_local_path("Photos\\2025\\2025-06\\IMG_0002.JPG")
    assert ctx.media.albums_for(row["id"]) == ["Family", "Holiday"]


def test_incremental_after_full_only_gets_new_items(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    fake_cloud.add("IMG_0100.HEIC", "2026-12-17T09:00:00", size=1500)
    res = run(ctx, fake_cloud)
    assert res.mode == SyncMode.INCREMENTAL
    assert res.files_downloaded == 1 and res.new_media == 1
    assert "--until-found" in fake_cloud.calls()[-1]
    assert ctx.media.counts_by_status() == {"completed": 6}


def test_no_duplicates_on_repeat_runs(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    res = run(ctx, fake_cloud, SyncMode.FULL)
    assert res.files_downloaded == 0 and res.new_media == 0
    assert ctx.media.counts_by_status() == {"completed": 5}
    assert ctx.media.duplicate_groups() == []


def test_identical_content_reported_as_duplicate(ctx, fake_cloud):
    fake_cloud.add("A.JPG", "2025-01-01T00:00:00", size=500, seed="same")
    fake_cloud.add("B.JPG", "2025-01-02T00:00:00", size=500, seed="same")
    run(ctx, fake_cloud)
    groups = ctx.media.duplicate_groups()
    assert len(groups) == 1 and groups[0]["count"] == 2


def test_failed_downloads_are_retried(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(fail_names=["IMG_0002.JPG"])
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.PARTIAL and res.files_failed == 1
    assert ctx.sync.has_completed(["full_scan"]) is False   # partial full scan doesn't count
    fake_cloud.set(fail_names=[])
    res2 = run(ctx, fake_cloud, SyncMode.RETRY_FAILED)
    assert res2.outcome == Outcome.SUCCESS and res2.files_downloaded == 1
    assert ctx.media.counts_by_status() == {"completed": 5}


def test_expired_session_stops_without_waiting(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(session_valid=False)
    start = time.monotonic()
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.AUTH_REQUIRED
    assert time.monotonic() - start < 20
    assert ctx.media.counts_by_status() == {}


def test_destination_unavailable(ctx, fake_cloud, tmp_path):
    missing_drive = "Q:\\PhotoVault" if os.name == "nt" else str(tmp_path / "file-not-dir")
    if os.name != "nt":
        Path(missing_drive).write_text("x")
    ctx.settings_service.update(backup_folder=missing_drive)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.DESTINATION_UNAVAILABLE
    assert fake_cloud.calls() == []


def test_not_configured(ctx, fake_cloud):
    ctx.settings_service.update(apple_id="")
    assert run(ctx, fake_cloud).outcome == Outcome.NOT_CONFIGURED


def test_cancel_mid_download_then_resume(ctx, fake_cloud):
    for i in range(12):
        fake_cloud.add(f"IMG_{i:04}.JPG", f"2025-02-{i + 1:02}T00:00:00", size=800)
    fake_cloud.set(delay=0.25)
    cancel = threading.Event()
    seen = []

    def progress(p):
        seen.append(p.downloaded)
        if p.downloaded >= 3:
            cancel.set()

    res = run(ctx, fake_cloud, cancel=cancel, progress=progress)
    assert res.outcome == Outcome.CANCELLED
    assert not list(ctx.backup.rglob("*.pvpart"))     # no partial files left behind
    done_first = len(list(ctx.backup.rglob("*.JPG")))
    assert 3 <= done_first < 12
    fake_cloud.set(delay=0)
    res2 = run(ctx, fake_cloud, SyncMode.FULL)
    assert res2.outcome == Outcome.SUCCESS
    assert res2.files_downloaded == 12 - done_first
    assert ctx.media.counts_by_status() == {"completed": 12}


def test_crash_leftover_temp_files_are_cleaned(ctx, fake_cloud):
    library(fake_cloud)
    stale = ctx.backup / "Photos" / "2025" / "IMG_9.JPG.pvpart"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"partial")
    run(ctx, fake_cloud)
    assert not stale.exists()


def test_corrupted_file_is_quarantined_and_redownloaded(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    target = ctx.backup / "Photos" / "2025" / "2025-06" / "IMG_0002.JPG"
    data = bytearray(target.read_bytes())
    data[-1] ^= 0xFF                       # same size, different content (bit rot)
    target.write_bytes(bytes(data))
    res = run(ctx, fake_cloud, SyncMode.VERIFY)
    assert res.index.quarantined == ["Photos\\2025\\2025-06\\IMG_0002.JPG"]
    assert res.needs_full_scan
    assert not target.exists()
    assert list((ctx.backup / "Quarantine").rglob("IMG_0002.JPG.*"))   # kept, not deleted
    res2 = run(ctx, fake_cloud, SyncMode.FULL)
    assert target.exists() and res2.files_downloaded == 1
    assert ctx.media.get_by_local_path("Photos\\2025\\2025-06\\IMG_0002.JPG")["download_status"] == "completed"


def test_invalid_file_content_is_rejected(ctx, fake_cloud):
    bad = ctx.backup / "Photos" / "2025" / "error.JPG"
    bad.parent.mkdir(parents=True)
    bad.write_text("<html>Service Unavailable</html>")
    res = run(ctx, fake_cloud, SyncMode.VERIFY)
    assert res.index.quarantined
    assert ctx.media.counts_by_status() == {}


def test_missing_file_triggers_full_scan(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    (ctx.backup / "Photos" / "2026" / "2026-01" / "IMG_0004.DNG").unlink()
    res = run(ctx, fake_cloud, SyncMode.VERIFY)
    assert res.needs_full_scan and len(res.index.missing) == 1


def test_never_passes_dangerous_options(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    run(ctx, fake_cloud, SyncMode.RESCAN)
    for argv in fake_cloud.calls():
        assert not {"--auto-delete", "--delete-after-download", "--keep-icloud-recent-days",
                    "--set-exif-datetime", "-p", "--password"} & set(argv)


def test_history_and_events_recorded(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    h = ctx.sync.last_successful()
    assert h["files_downloaded"] == 5
    assert any("started" in e["message"] for e in ctx.sync.events())


def test_progress_is_reported_on_the_thread_running_the_backup(ctx, fake_cloud):
    # The worker publishes progress through a Database made on the backup thread;
    # calling back from icloudpd's output-reader thread made every update fail.
    library(fake_cloud)
    fake_cloud.set(delay=0.6)
    seen: list[tuple[int, int]] = []
    run(ctx, fake_cloud, progress=lambda p: seen.append((threading.get_ident(), p.downloaded)))
    assert {t for t, _ in seen} == {threading.get_ident()}
    assert any(0 < n for _, n in seen)   # downloads still show up while running


def test_download_errors_are_saved_as_events(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(fail_names=["IMG_0002.JPG"])
    run(ctx, fake_cloud)
    errors = [e["message"] for e in ctx.sync.events() if e["level"] == "error"]
    assert any("IMG_0002.JPG" in m for m in errors)


def test_apple_refusing_during_backup_is_retried_later(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(auth="throttled")
    assert run(ctx, fake_cloud).outcome == Outcome.ICLOUD_UNAVAILABLE


def test_search_media(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    assert len(ctx.media.search(media_types=("video",))) == 1
    assert len(ctx.media.search(text="0002")) == 1
    assert len(ctx.media.search(album="Holiday")) == 3
    assert len(ctx.media.search(date_from="2025-01-01", date_to="2026-01-01")) == 2


def test_drive_unplugged_mid_backup(ctx, fake_cloud, monkeypatch):
    library(fake_cloud)
    import app.services.sync_engine as se
    real = se.check_destination
    calls = {"n": 0}

    def flaky(path, **kw):
        calls["n"] += 1
        status = real(path, **kw)
        if calls["n"] > 1:   # available at the start, gone after the download
            from app.storage.disk import DestinationState, DestinationStatus
            return DestinationStatus(DestinationState.MISSING, path, message="gone")
        return status

    monkeypatch.setattr(se, "check_destination", flaky)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.DESTINATION_UNAVAILABLE
    assert ctx.media.counts_by_status().get("missing", 0) == 0     # nothing wrongly marked missing


def test_disk_full_reported(ctx, fake_cloud):
    from app.icloud.output_parser import Ev, parse_line
    assert parse_line("2026-01-01 00:00:00 ERROR    OSError: [Errno 28] No space left on device").kind == Ev.DISK_FULL
    assert parse_line("2026-01-01 00:00:00 ERROR    PermissionError: [WinError 5] Access is denied").kind == Ev.PERMISSION_DENIED


def test_indexer_is_fast_on_unchanged_library(ctx, fake_cloud):
    """3,000 files: the first pass hashes everything, the second only checks size and date."""
    import time as _t
    root = ctx.backup / "Photos" / "2024" / "2024-01"
    root.mkdir(parents=True)
    for i in range(3000):
        (root / f"IMG_{i:05}.JPG").write_bytes(b"\xff\xd8\xff\xe0" + i.to_bytes(4, "big") * 64)
    t0 = _t.monotonic()
    first = run(ctx, fake_cloud, SyncMode.VERIFY)
    t1 = _t.monotonic()
    second = SyncEngine(ctx, engine=fake_cloud.engine).run(SyncMode.INCREMENTAL)
    t2 = _t.monotonic()
    assert first.index.new_files == 3000
    assert second.index.unchanged == 3000 and second.index.new_files == 0
    assert (t2 - t1) < max(5.0, (t1 - t0))


# ---------------------------------------------------------------- Hidden album
def hidden_library(fake_cloud):
    fake_cloud.add("IMG_0001.HEIC", "2024-03-02T10:00:00", size=3000)
    fake_cloud.add("IMG_0900.HEIC", "2025-06-01T09:00:00", size=2500, hidden=True, live=True)
    fake_cloud.add("IMG_0901.MOV", "2025-06-02T09:00:00", type="video", size=5000, hidden=True)


def test_hidden_items_are_backed_up_into_hidden_folder(ctx, fake_cloud):
    hidden_library(fake_cloud)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.SUCCESS, res.errors
    b = ctx.backup
    assert (b / "Photos" / "2024" / "2024-03" / "IMG_0001.HEIC").exists()
    assert (b / "Hidden" / "Photos" / "2025" / "2025-06" / "IMG_0900.HEIC").exists()
    assert (b / "Hidden" / "LivePhotos" / "2025" / "2025-06" / "IMG_0900_HEVC.MOV").exists()
    assert (b / "Hidden" / "Videos" / "2025" / "2025-06" / "IMG_0901.MOV").exists()
    assert not (b / "Photos" / "2025").exists()          # hidden items stay out of Photos
    assert res.files_downloaded == 4
    assert ctx.media.counts_by_status() == {"completed": 4}
    assert ctx.media.get_by_local_path("Hidden\\Photos\\2025\\2025-06\\IMG_0900.HEIC")
    hidden_calls = [c for c in fake_cloud.calls() if "--album" in c and "--list-albums" not in c
                    and c[c.index("--album") + 1] == "Hidden"]
    assert len(hidden_calls) == 1
    # a second run finds nothing new in either pass
    again = run(ctx, fake_cloud, SyncMode.FULL)
    assert again.files_downloaded == 0 and again.new_media == 0


def hidden_runs(fake_cloud) -> int:
    return sum(1 for c in fake_cloud.calls() if "--album" in c and c[c.index("--album") + 1] == "Hidden")


def test_hidden_album_skipped_when_setting_off(ctx, fake_cloud):
    hidden_library(fake_cloud)
    run(ctx, fake_cloud)
    assert hidden_runs(fake_cloud) == 1
    ctx.settings_service.update(include_hidden_in_backups=False)
    res = run(ctx, fake_cloud, SyncMode.FULL)
    assert res.outcome == Outcome.SUCCESS
    assert hidden_runs(fake_cloud) == 1
    # files backed up earlier are still verified, never reported missing
    assert ctx.media.counts_by_status() == {"completed": 4}
    assert res.index is not None and res.index.missing == []


def test_hidden_pass_not_run_after_sign_in_problem(ctx, fake_cloud):
    hidden_library(fake_cloud)
    fake_cloud.set(session_valid=False)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.AUTH_REQUIRED
    assert not any("--album" in c for c in fake_cloud.calls())


def test_hidden_pass_failures_make_backup_partial(ctx, fake_cloud):
    hidden_library(fake_cloud)
    fake_cloud.set(fail_names=["IMG_0901.MOV"])
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.PARTIAL and res.files_failed == 1
    assert (ctx.backup / "Photos" / "2024" / "2024-03" / "IMG_0001.HEIC").exists()


def test_live_records_appear_during_download(ctx, fake_cloud):
    for i in range(6):
        fake_cloud.add(f"IMG_{i:04}.JPG", f"2025-03-{i + 1:02}T00:00:00", size=900)
    fake_cloud.set(delay=0.4)
    seen = []

    def progress(p):
        if p.phase == "downloading" and p.downloaded >= 4:
            seen.append(ctx.media.counts_by_status().get("completed", 0))

    res = run(ctx, fake_cloud, progress=progress)
    assert res.outcome == Outcome.SUCCESS, res.errors
    assert seen and max(seen) >= 2          # recorded while icloudpd was still running
    assert ctx.media.counts_by_status() == {"completed": 6}


def test_cancel_stops_live_recorder(ctx, fake_cloud):
    for i in range(12):
        fake_cloud.add(f"IMG_{i:04}.JPG", f"2025-02-{i + 1:02}T00:00:00", size=800)
    fake_cloud.set(delay=0.25)
    cancel = threading.Event()

    def progress(p):
        if p.downloaded >= 3:
            cancel.set()

    res = run(ctx, fake_cloud, cancel=cancel, progress=progress)
    assert res.outcome == Outcome.CANCELLED
    assert not [t for t in threading.enumerate() if t.name == "live-recorder" and t.is_alive()]


# ---------------------------------------------------------------- several accounts
def two_accounts(ctx, fake_cloud, tmp_path):
    """Account A is the adopted legacy account; Sara (B) has her own folder and library."""
    from app.services.app_context import adopt_current_account
    library(fake_cloud)
    fake_cloud.set(users={"sara@example.com": {"assets": [
        {"name": "SARA_0001.HEIC", "date": "2025-03-01T10:00:00", "type": "photo", "size": 1200},
        {"name": "SARA_0002.JPG", "date": "2025-03-02T10:00:00", "type": "photo", "size": 900,
         "albums": ["Garden"]}]}})
    a = adopt_current_account(ctx)
    b = ctx.accounts.upsert("sara@example.com")
    sara_folder = tmp_path / "SaraBackup"
    ctx.accounts.update_profile(b, display_name="Sara", backup_folder=str(sara_folder),
                                session_dir=str(ctx.paths.session_dir / "accounts" / str(b)))
    return a, b, sara_folder


def test_two_accounts_back_up_into_own_folders(ctx, fake_cloud, tmp_path):
    a, b, sara_folder = two_accounts(ctx, fake_cloud, tmp_path)
    ctx_a, ctx_b = ctx.for_account(a), ctx.for_account(b)
    res_a = run(ctx_a, fake_cloud)
    res_b = run(ctx_b, fake_cloud)
    assert res_a.outcome == Outcome.SUCCESS, res_a.errors
    assert res_b.outcome == Outcome.SUCCESS, res_b.errors
    assert res_b.mode == SyncMode.FULL        # Sara's first backup, though A has a full scan
    assert (ctx.backup / "Photos" / "2024" / "2024-03" / "IMG_0001.HEIC").exists()
    assert (sara_folder / "Photos" / "2025" / "2025-03" / "SARA_0001.HEIC").exists()
    assert not (sara_folder / "Photos" / "2024").exists()
    assert not list(ctx.backup.rglob("SARA_*"))
    assert ctx_a.media.counts_by_status() == {"completed": 5}
    assert ctx_b.media.counts_by_status() == {"completed": 2}
    assert {r["name"] for r in ctx_b.media.albums_with_counts()} == {"Garden"}
    assert ctx_a.session_dir == ctx.paths.session_dir
    assert ctx_b.session_dir == ctx.paths.session_dir / "accounts" / str(b)
    assert ctx_b.session_dir.is_dir()
    sara_calls = [c for c in fake_cloud.calls() if "sara@example.com" in c]
    assert sara_calls
    for call in sara_calls:
        assert call[call.index("--cookie-directory") + 1] == str(ctx_b.session_dir)
    assert {j["account_id"] for j in ctx_b.sync.jobs()} == {b}
    assert {j["account_id"] for j in ctx_a.sync.jobs()} == {a}


def test_snapshot_holds_only_that_account(ctx, fake_cloud, tmp_path):
    import sqlite3
    a, b, sara_folder = two_accounts(ctx, fake_cloud, tmp_path)
    run(ctx.for_account(a), fake_cloud)
    run(ctx.for_account(b), fake_cloud)
    for folder, own, other, apple_id in ((sara_folder, b, a, "sara@example.com"),
                                        (ctx.backup, a, b, "me@example.com")):
        snapshot = folder / "Database" / "photovault.db"
        con = sqlite3.connect(snapshot)
        try:
            one = lambda sql, *p: con.execute(sql, p).fetchone()[0]
            assert one("SELECT COUNT(*) FROM media WHERE account_id=?", other) == 0
            assert one("SELECT COUNT(*) FROM media WHERE account_id=?", own) > 0
            assert [r[0] for r in con.execute("SELECT id FROM accounts")] == [own]
            assert one("SELECT COUNT(*) FROM sync_jobs WHERE account_id IS NOT ?", own) == 0
            assert one("SELECT COUNT(*) FROM albums WHERE account_id=?", other) == 0
            assert one("SELECT value FROM settings WHERE key='apple_id'") == f'"{apple_id}"'
            assert one("SELECT value FROM settings WHERE key='backup_folder'") == \
                json.dumps(str(folder))
            assert one("PRAGMA journal_mode") == "delete"   # one self-contained file
        finally:
            con.close()
        assert not list(snapshot.parent.glob("*.pvtmp*"))
    # the live database still holds both accounts
    assert ctx.media.counts_by_status() == {"completed": 7}


@pytest.mark.parametrize("step", ["filter", "rename"])
def test_failed_snapshot_leaves_no_unfiltered_copy(ctx, fake_cloud, tmp_path, monkeypatch, step):
    from app.database.repositories import AccountRepository
    a, b, sara_folder = two_accounts(ctx, fake_cloud, tmp_path)
    assert run(ctx.for_account(a), fake_cloud).outcome == Outcome.SUCCESS

    def boom(*args, **kwargs):
        raise OSError("disk full")
    if step == "filter":
        monkeypatch.setattr(AccountRepository, "delete_account_data", boom)
    else:
        real_replace = Path.replace
        monkeypatch.setattr(Path, "replace", lambda self, target: boom()
                            if self.name.endswith(".db.pvtmp") else real_replace(self, target))
    res = run(ctx.for_account(b), fake_cloud)
    assert res.outcome == Outcome.SUCCESS, res.errors
    database_dir = sara_folder / "Database"
    assert not list(database_dir.glob("*.pvtmp*"))
    assert not (database_dir / "photovault.db").exists()


def test_an_incomplete_listing_is_partial_and_hidden_is_still_backed_up(ctx, fake_cloud):
    """icloudpd saves what it was given and ends with exit code 1 when iCloud's list stopped
    early. The rest comes on the next run, which must be a full one."""
    library(fake_cloud)
    fake_cloud.add("IMG_0900.HEIC", "2025-06-01T09:00:00", hidden=True)
    fake_cloud.set(listing_incomplete=True)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.PARTIAL
    assert hidden_runs(fake_cloud) == 1
    res = run(ctx, fake_cloud, SyncMode.INCREMENTAL)
    assert res.mode == SyncMode.FULL and res.outcome == Outcome.PARTIAL


def test_an_incomplete_listing_later_on_makes_the_next_quick_check_a_full_scan(ctx, fake_cloud):
    library(fake_cloud)
    assert run(ctx, fake_cloud).outcome == Outcome.SUCCESS
    fake_cloud.set(listing_incomplete=True)
    res = run(ctx, fake_cloud, SyncMode.FULL)        # nothing new to download, list cut short
    assert res.outcome == Outcome.PARTIAL and res.files_downloaded == 0
    fake_cloud.set(listing_incomplete=False)
    assert run(ctx, fake_cloud, SyncMode.INCREMENTAL).mode == SyncMode.FULL
