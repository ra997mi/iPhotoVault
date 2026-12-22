"""The "Not saved" list: every photo that is not in the backup, by name and with the reason."""

import pytest

pytest.importorskip("PySide6")

from app.services.not_saved import describe, not_saved
from app.services.sync_engine import SyncMode
from tests.test_gui import gctx, window  # noqa: F401
from tests.test_sync_engine import ctx, library, run  # noqa: F401


def listed(ctx) -> dict:
    items = not_saved(ctx.media, ctx.sync)
    assert len({i.name for i in items}) == len(items)
    return {i.name: i.why for i in items}


@pytest.mark.parametrize("message,name,why", [
    ("Could not download IMG_1.HEIC. Please try again later.", "IMG_1.HEIC", "download failed"),
    (r"Could not download all of E:\B\IMG 1.MOV (5 of 9 bytes); it will be resumed on the next run", "IMG 1.MOV", "cut off"),
    ("Could not find URL to download IMG_1.HEIC for size original", "IMG_1.HEIC", "no download link"),
    (r"Could not connect to iCloud to download E:\B\IMG_1.HEIC: timeout: x", "IMG_1.HEIC", "connection"),
    (r"Connection lost while downloading E:\B\IMG_1.HEIC: reset", "IMG_1.HEIC", "connection"),
    (r"E:\B\IMG_1.HEIC has 5 bytes, but iCloud says it has 9; it wasn't saved and will be downloaded again on the next run", "IMG_1.HEIC", "cut off"),
    (r"Got E:\B\IMG_1.HEIC from byte unknown instead of 5; it will be retried on the next run", "IMG_1.HEIC", "cut off"),
    (r"IOError while writing file to E:\B\IMG_1.HEIC: [Errno 22] Invalid argument. Skipping this file...", "IMG_1.HEIC", "written"),
    ("Error downloading IMG_1.HEIC, retrying after 5 seconds...", "IMG_1.HEIC", "download failed"),
    (r"Could not create folder E:\B\Photos\2025", "2025", "folder"),
    (r"Photos\2025\IMG_1.HEIC is damaged but could not be moved to Quarantine. Is it open in another program?", "IMG_1.HEIC", "damaged"),
    ("Not available in iCloud: original size does not exist for IMG_1.HEIC. Skipping...", "IMG_1.HEIC", "iCloud has no complete file"),
    ("Not available in iCloud: KeyError: 'x' attribute was not found in the photo fields.", "(no name)", "iCloud has no complete file"),
    (r"Could not be read: Photos\2025\IMG_1.HEIC", "IMG_1.HEIC", "could not be read"),
])
def test_every_message_gives_a_name_and_a_reason(message, name, why):
    got = describe(message)
    assert got.name == name and why.lower() in got.why.lower()


def test_an_error_that_is_about_no_file_is_not_listed():
    assert describe("Traceback (most recent call last):") is None


def test_nothing_is_listed_when_everything_is_saved(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    assert listed(ctx) == {}


def test_a_failed_download_is_listed_until_it_is_saved(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(fail_names=["IMG_0002.JPG"])
    run(ctx, fake_cloud)
    assert list(listed(ctx)) == ["IMG_0002.JPG"]
    fake_cloud.set(fail_names=[])
    run(ctx, fake_cloud)
    assert listed(ctx) == {}


def test_a_photo_icloud_cannot_deliver_is_listed_once(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(skip={"IMG_0004.DNG": "no_original"})
    run(ctx, fake_cloud)
    run(ctx, fake_cloud)
    assert list(listed(ctx)) == ["IMG_0004.DNG"]


def test_a_photo_that_is_gone_from_the_folder_is_listed(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    next(ctx.backup.rglob("IMG_0003.MOV")).unlink()
    run(ctx, fake_cloud, SyncMode.VERIFY)
    assert listed(ctx) == {r"Videos\2025\2025-06\IMG_0003.MOV": "File is no longer in the backup folder"}


def test_a_missing_file_that_fails_again_is_listed_once(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    next(ctx.backup.rglob("IMG_0003.MOV")).unlink()
    run(ctx, fake_cloud, SyncMode.VERIFY)
    fake_cloud.set(fail_names=["IMG_0003.MOV"])
    run(ctx, fake_cloud, SyncMode.FULL)
    ((name, why),) = listed(ctx).items()
    assert name.endswith("IMG_0003.MOV") and "connection" in why


def test_problems_of_another_account_are_not_listed(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(fail_names=["IMG_0002.JPG"])
    run(ctx, fake_cloud)
    other = ctx.for_account(ctx.accounts.upsert("other@example.com"))
    assert not_saved(other.media, other.sync) == []


def test_activity_shows_the_list_only_when_needed(gctx, window):
    page = window().pages["activity"]
    page.load()
    assert page.not_saved_box.isHidden()
    gctx.media.mark_missing(1, "File missing or damaged on disk")
    page.load()
    assert not page.not_saved_box.isHidden()
    assert page.not_saved_title.text() == "Not saved: 1 file"
    assert page.not_saved.item(0, 0).text() == gctx.media.get(1)["local_path"]
