"""icloudpd can leave an item out and still end normally. Every such item is counted once and
the backup never says that everything was saved."""

import pytest

from app.icloud.output_parser import Ev, parse_line
from app.services.errors import Outcome
from app.services.sync_engine import SyncMode
from tests.test_sync_engine import ctx, library, run  # noqa: F401

T = "2026-12-22 10:00:00 "


@pytest.mark.parametrize("line,kind", [
    (T + "ERROR    original size does not exist for IMG_1.HEIC. Skipping...", Ev.ITEM_UNAVAILABLE),
    ("KeyError: 'resOriginalRes' attribute was not found in the photo fields.", Ev.ITEM_UNAVAILABLE),
    (T + "WARNING  Skipping asset A1: its master record B2 was not returned", Ev.ITEM_UNAVAILABLE),
    (T + "ERROR    Could not create folder E:\\B\\Photos\\2025", Ev.DOWNLOAD_GAVE_UP),
    (T + "ERROR    Could not download IMG_1.HEIC. Please try again later.", Ev.DOWNLOAD_GAVE_UP),
    (T + "ERROR    IOError while writing file to E:\\x: [Errno 22] Invalid. Skipping this file...",
     Ev.DOWNLOAD_ERROR),
    (T + "ERROR    Got E:\\x from byte unknown instead of 5; it will be retried on the next run",
     Ev.DOWNLOAD_ERROR),
    (T + "ERROR    E:\\x has 5 bytes, but iCloud says it has 9; it wasn't saved", Ev.DOWNLOAD_ERROR),
    (T + "ERROR    Something nobody has seen before", Ev.UNKNOWN_ERROR),
    # only the date is odd; the photo is saved
    (T + "ERROR    Could not convert photo created date to local timezone (1905-01-01)", Ev.LOG),
    (T + "ERROR    Photo created date was not valid (0005-01-01)", Ev.LOG),
])
def test_every_way_to_skip_an_item_is_recognised(line, kind):
    assert parse_line(line).kind == kind


@pytest.mark.parametrize("why", ["no_folder", "io_error"])
def test_an_item_that_could_not_be_written_makes_the_backup_partial(ctx, fake_cloud, why):
    library(fake_cloud)
    fake_cloud.set(skip={"IMG_0002.JPG": why})
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.PARTIAL and res.files_failed == 1


def test_a_failed_download_is_counted_once(ctx, fake_cloud):
    """icloudpd prints two lines for it: why it failed, and that it gave up."""
    library(fake_cloud)
    fake_cloud.set(fail_names=["IMG_0002.JPG", "IMG_0003.MOV"])
    assert run(ctx, fake_cloud).files_failed == 2


@pytest.mark.parametrize("why", ["no_original", "bad_record", "no_master"])
def test_an_item_icloud_cannot_deliver_is_reported(ctx, fake_cloud, why):
    library(fake_cloud)
    fake_cloud.set(skip={"IMG_0002.JPG": why})
    res = run(ctx, fake_cloud)
    assert res.files_unavailable == 1 and res.files_failed == 0
    assert "1 item" in res.message and "could not be saved" in res.message
    assert ctx.sync.unavailable_items() == 1


def test_an_item_icloud_cannot_deliver_does_not_repeat_full_scans(ctx, fake_cloud):
    """Reading the whole library again every 30 minutes would not bring it."""
    library(fake_cloud)
    fake_cloud.set(skip={"IMG_0004.DNG": "no_original"})
    run(ctx, fake_cloud)
    res = run(ctx, fake_cloud)
    assert res.mode == SyncMode.INCREMENTAL
    assert ctx.sync.unavailable_items() == 1          # the same item, not a second one


def test_an_item_that_is_delivered_later_is_forgotten(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(skip={"IMG_0004.DNG": "no_original"})
    run(ctx, fake_cloud)
    fake_cloud.set(skip={})
    run(ctx, fake_cloud, SyncMode.FULL)
    assert ctx.sync.unavailable_items() == 0


def test_events_and_errors_hold_no_secret(ctx, fake_cloud):
    """The Activity page, the diagnostics and the copy of the database in the backup folder all
    show these messages."""
    library(fake_cloud)
    fake_cloud.set(write_error="[Errno 22] token=SECRETVALUE99 for someone@example.com")
    res = run(ctx, fake_cloud)
    told = "\n".join([*(e["message"] for e in ctx.sync.events(100)), *res.errors, res.message])
    assert "Errno 22" in told
    assert "SECRETVALUE99" not in told and "someone@example.com" not in told
