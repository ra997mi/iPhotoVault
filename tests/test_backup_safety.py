"""The backup must not lose, hide or endlessly re-download photos: odd but healthy files,
the wrong disk under the right drive letter, unreadable folders, changing folders."""

import os
import shutil
from pathlib import Path

import pytest

from app.downloader.indexer import LibraryIndexer
from app.scheduler.schedule import Scheduler
from app.services.errors import Outcome
from app.services.relocation import RelocationError, relocate
from app.services.sync_engine import SyncMode
from app.storage.layout import LibraryLayout
from app.storage.verify import looks_valid
from app.workers.ipc import WorkerClient
from tests.test_sync_engine import ctx, library, run  # noqa: E402,F401
from tests.test_worker import Clock, make_worker, tick_until_idle, wctx  # noqa: F401

JPEG = b"\xff\xd8\xff\xe0" + b"j" * 600
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 600
HEIC = b"\x00\x00\x00\x18ftypheic" + b"h" * 600


def index(ctx, **kw):
    s = ctx.settings
    acc = ctx.accounts.upsert(s.apple_id)
    layout = LibraryLayout.from_settings(s.backup_folder, s)
    layout.ensure()
    return LibraryIndexer(ctx.media, layout, acc).run(**kw)


def put(ctx, rel, data=JPEG):
    p = ctx.backup / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# ------------------------------------------------ healthy files with the wrong extension
@pytest.mark.parametrize("name,data", [
    ("a.JPG", PNG), ("b.JPG", HEIC), ("c.PNG", JPEG), ("d.HEIC", JPEG),
    ("e.TIF", b"II+\x00" + b"x" * 60), ("f.GIF", b"RIFF\x00\x00\x00\x00WEBPVP8 ")])
def test_a_healthy_photo_with_another_extension_is_kept(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    assert looks_valid(p)[0]


@pytest.mark.parametrize("data", [b"", b"<!DOCTYPE html><html>", b'{"error": 1}', b"\x00" * 600])
def test_broken_files_are_still_rejected(tmp_path, data):
    p = tmp_path / "a.JPG"
    p.write_bytes(data)
    assert not looks_valid(p)[0]


def test_a_file_that_stays_damaged_does_not_cause_a_scan_every_minute():
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(SyncMode.INCREMENTAL, Outcome.SUCCESS, needs_full_scan=True)
    clock.advance(61)
    assert s.due() and s.next_mode() == SyncMode.FULL           # fetched again soon
    s.record(SyncMode.FULL, Outcome.SUCCESS, needs_full_scan=True)
    clock.advance(61)
    assert not s.due()                                          # damaged again: wait


# ------------------------------------------------ the right letter, the wrong disk
def test_vanished_backup_folder_is_not_created_again(ctx, fake_cloud, tmp_path):
    library(fake_cloud)
    run(ctx, fake_cloud)
    ctx.backup.rename(tmp_path / "unplugged")       # the drive root is there, the folder is not
    calls = len(fake_cloud.calls())
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.DESTINATION_UNAVAILABLE
    assert not ctx.backup.exists() and len(fake_cloud.calls()) == calls
    assert ctx.media.counts_by_status() == {"completed": 5}
    (tmp_path / "unplugged").rename(ctx.backup)
    assert run(ctx, fake_cloud).outcome == Outcome.SUCCESS


# ------------------------------------------------ indexing
def test_a_folder_that_cannot_be_listed_does_not_lose_its_files(ctx, monkeypatch):
    put(ctx, "Photos/2025/2025-01/A.JPG")
    put(ctx, "Photos/2025/2025-02/B.JPG", JPEG + b"b")
    index(ctx)
    real = os.scandir

    def scandir(path="."):
        if str(path).endswith("2025-01"):
            raise OSError(5, "Input/output error", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    res = index(ctx)
    assert res.missing == [] and res.unreadable
    assert ctx.media.counts_by_status() == {"completed": 2}


def test_an_unreadable_file_is_reported_not_quarantined(ctx, monkeypatch):
    p = put(ctx, "Photos/2025/2025-01/A.JPG")
    index(ctx)
    os.utime(p, (1, 1))

    def broken(path):
        raise PermissionError(13, "in use")

    monkeypatch.setattr("app.downloader.indexer.looks_valid", broken)
    res = index(ctx)
    assert res.unreadable == ["Photos\\2025\\2025-01\\A.JPG"] and p.exists()
    assert not res.quarantined and not res.missing


def test_a_photo_dated_before_1970_does_not_stop_the_index(ctx):
    p = put(ctx, "Photos/1965/1965-01/OLD.JPG")
    put(ctx, "Photos/2025/2025-01/NEW.JPG", JPEG + b"n")
    try:
        os.utime(p, (-150_000_000, -150_000_000))
    except OSError:
        pytest.skip("this file system has no dates before 1970")
    assert index(ctx).new_files == 2
    assert ctx.media.get_by_local_path("Photos\\1965\\1965-01\\OLD.JPG")["capture_date"][:4] == "1965"


def test_a_damaged_file_that_cannot_be_moved_is_reported(ctx, fake_cloud, monkeypatch):
    library(fake_cloud)
    run(ctx, fake_cloud)
    victim = ctx.backup / "Photos/2025/2025-06/IMG_0002.JPG"
    victim.write_bytes(JPEG)

    def refuse(src, dest, **kw):
        raise PermissionError(13, "in use")

    monkeypatch.setattr("app.downloader.indexer.atomic_move", refuse)
    res = run(ctx, fake_cloud, SyncMode.VERIFY)
    assert res.outcome == Outcome.PARTIAL and res.files_failed == 1
    assert any("IMG_0002.JPG" in e["message"] for e in ctx.sync.events())


def test_turning_off_the_videos_folder_keeps_the_videos(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    ctx.settings_service.update(separate_videos_folder=False, separate_live_photos_folder=False)
    res = index(ctx, full_verify=True)
    assert res.missing == [] and res.rehashed == 5
    assert ctx.media.counts_by_type() == {"photo": 2, "live_photo_video": 1, "video": 1, "raw": 1}


@pytest.mark.parametrize("name", ["a.jxl", "a.avif", "a.nrw", "a.crw", "a.pef", "a.srw", "a.mpg", "a.mkv"])
def test_more_file_types_are_recognised(name):
    assert LibraryLayout(Path("E:/B")).classify(Path("E:/B/Photos") / name)


# ------------------------------------------------ changing the backup folder
def test_copying_needs_the_old_drive(ctx, fake_cloud, tmp_path):
    library(fake_cloud)
    run(ctx, fake_cloud)
    ctx.backup.rename(tmp_path / "unplugged")
    with pytest.raises(RelocationError):
        relocate(ctx, str(tmp_path / "New"), copy_existing=True)
    assert ctx.settings.backup_folder == str(ctx.backup)


def test_copy_continues_and_checks_what_is_already_there(ctx, fake_cloud, tmp_path):
    library(fake_cloud)
    run(ctx, fake_cloud)
    new = tmp_path / "New"
    rel = "Photos/2025/2025-06/IMG_0002.JPG"
    good = "Videos/2025/2025-06/IMG_0003.MOV"
    for r in (rel, good):
        (new / r).parent.mkdir(parents=True)
        shutil.copy2(ctx.backup / r, new / r)
    size = (new / rel).stat().st_size
    (new / rel).write_bytes(b"\xff\xd8\xff" + b"?" * (size - 3))      # same size, damaged
    res = relocate(ctx, str(new), copy_existing=True)
    assert not res.switched and res.skipped == 1
    assert len(res.failures) == 1 and "IMG_0002.JPG" in res.failures[0]


def test_only_what_is_left_to_copy_needs_space(ctx, fake_cloud, tmp_path, monkeypatch):
    from app.storage.disk import GB, DestinationState, DestinationStatus
    library(fake_cloud)
    run(ctx, fake_cloud)
    new = tmp_path / "New"
    shutil.copytree(ctx.backup / "Photos", new / "Photos")
    left = sum(f.stat().st_size for d in ("Videos", "LivePhotos")
               for f in (ctx.backup / d).rglob("*") if f.is_file())
    monkeypatch.setattr("app.services.relocation.check_destination", lambda *a, **k:
                        DestinationStatus(DestinationState.OK, str(new), 10 * GB, GB + left))
    assert relocate(ctx, str(new), copy_existing=True).switched


def test_a_folder_with_someone_elses_photos_is_refused(ctx, tmp_path):
    from app.services.account_service import AccountService
    svc = AccountService(ctx.accounts, None, ctx.paths)
    own = tmp_path / "Disk"
    (own / "Photos" / "Wedding").mkdir(parents=True)
    (own / "Photos" / "Wedding" / "1.jpg").write_bytes(JPEG)
    assert "Photos" in svc.check_new_folder(str(own))
    assert not (own / "Database").exists()
    with pytest.raises(RelocationError):
        relocate(ctx, str(own), copy_existing=False)
    (own / "Database").mkdir()                       # an earlier iPhotoVault backup: welcome
    assert svc.check_new_folder(str(own)) is None


# ------------------------------------------------ Apple refuses
def test_apple_refusing_is_given_hours_not_a_minute(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(auth="throttled")
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.ICLOUD_UNAVAILABLE and "refusing" in res.message
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(res.mode, res.outcome, retry_after_s=res.retry_after_s)
    clock.advance(2 * 3600)
    assert not s.due()
    clock.advance(2 * 3600)
    assert s.due()


# ------------------------------------------------ the drive is full
@pytest.mark.parametrize("error,outcome", [
    ("OSError: [Errno 28] No space left on device", "disk_full"),
    ("PermissionError: [WinError 5] Access is denied", "permission_denied")])
def test_a_full_drive_does_not_start_icloudpd_every_minute(wctx, fake_cloud, error, outcome):
    """There can be room for the check before the backup but not for the next video. Each try
    signs in to iCloud and lists the library, so it waits as long as between two backups."""
    fake_cloud.set(write_error=error)
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == outcome
    calls = len(fake_cloud.calls())
    for _ in range(5):
        clock.advance(61)
        tick_until_idle(w)
    assert len(fake_cloud.calls()) == calls
    clock.advance(30 * 60)
    tick_until_idle(w)
    assert len(fake_cloud.calls()) > calls


def test_a_missing_drive_is_still_looked_for_every_minute():
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(SyncMode.INCREMENTAL, Outcome.DESTINATION_UNAVAILABLE)
    assert s.next_run_at - clock() == 60
    s.record(SyncMode.INCREMENTAL, Outcome.DISK_FULL)     # found before icloudpd was started
    assert s.next_run_at - clock() == 60
