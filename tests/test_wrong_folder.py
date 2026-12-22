"""Another disk can get the backup drive's letter. A folder that does not hold the backup is
never written to, and never makes the backed-up photos look lost."""

import shutil

import pytest

from app.main import main
from app.services.errors import Outcome
from app.services.relocation import RelocationError, relocate
from app.services.sync_engine import SyncMode
from tests.test_sync_engine import ctx, library, run  # noqa: F401


@pytest.fixture
def swapped(ctx, fake_cloud):
    """A finished backup, then another disk (an empty folder) in its place."""
    library(fake_cloud)
    assert run(ctx, fake_cloud).outcome == Outcome.SUCCESS
    ctx.backup.rename(ctx.backup.with_name("Real"))
    ctx.backup.mkdir()
    return ctx


@pytest.mark.parametrize("mode", [SyncMode.INCREMENTAL, SyncMode.FULL, SyncMode.VERIFY,
                                  SyncMode.ALBUMS])
def test_another_disk_with_the_same_letter_is_left_alone(swapped, fake_cloud, mode):
    before = len(fake_cloud.calls())
    res = run(swapped, fake_cloud, mode)
    assert res.outcome == Outcome.DESTINATION_UNAVAILABLE
    assert "This is not your backup folder" in res.message
    assert swapped.media.counts_by_status() == {"completed": 5}
    assert list(swapped.backup.iterdir()) == []
    assert len(fake_cloud.calls()) == before


def test_it_goes_on_when_the_right_disk_is_back(swapped, fake_cloud):
    run(swapped, fake_cloud)
    shutil.rmtree(swapped.backup)
    swapped.backup.with_name("Real").rename(swapped.backup)
    res = run(swapped, fake_cloud)
    assert res.outcome == Outcome.SUCCESS and res.files_downloaded == 0


def test_also_when_every_photo_is_marked_missing(swapped, fake_cloud):
    for row in swapped.media.completed_for_account(swapped.accounts.list()[0]["id"]):
        swapped.media.mark_missing(row["id"])
    assert run(swapped, fake_cloud).outcome == Outcome.DESTINATION_UNAVAILABLE


def test_disk_swapped_while_downloading_marks_nothing_missing(ctx, fake_cloud, monkeypatch):
    from app.downloader.indexer import LibraryIndexer
    library(fake_cloud)
    run(ctx, fake_cloud)
    real = LibraryIndexer.run

    def swap_then_index(self, **kw):
        shutil.rmtree(ctx.backup)
        ctx.backup.mkdir()
        return real(self, **kw)

    monkeypatch.setattr(LibraryIndexer, "run", swap_then_index)
    res = run(ctx, fake_cloud, SyncMode.VERIFY)
    assert ctx.media.counts_by_status() == {"completed": 5}
    assert res.outcome == Outcome.DESTINATION_UNAVAILABLE


def test_choosing_the_emptied_folder_again_starts_over(swapped, fake_cloud):
    res = relocate(swapped, str(swapped.backup), copy_existing=False)
    assert res.switched
    res = run(swapped, fake_cloud, SyncMode.FULL)
    assert res.outcome == Outcome.SUCCESS and res.files_downloaded == 5


def test_the_current_folder_cannot_be_copied_to_itself(swapped):
    with pytest.raises(RelocationError):
        relocate(swapped, str(swapped.backup), copy_existing=True)


def test_a_new_folder_is_ready_for_the_next_backup(ctx, fake_cloud, tmp_path):
    library(fake_cloud)
    run(ctx, fake_cloud)
    relocate(ctx, str(tmp_path / "New"), copy_existing=False)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.SUCCESS and res.files_downloaded == 5


def test_a_folder_set_on_the_command_line_is_ready_too(ctx, fake_cloud, tmp_path):
    library(fake_cloud)
    run(ctx, fake_cloud)
    account = ctx.accounts.list()[0]
    ctx.accounts.update_profile(account["id"], backup_folder=str(ctx.backup), enabled=1)
    assert main(["--data-dir", str(ctx.paths.root), "--account", "me@example.com",
                 "--set-backup-folder", str(tmp_path / "New")]) == 0
    scoped = ctx.for_account(account["id"])
    assert scoped.settings.backup_folder == str(tmp_path / "New")
    assert run(scoped, fake_cloud).outcome == Outcome.SUCCESS


def test_a_folder_of_an_older_version_that_never_finished_a_backup_is_recognised(ctx, fake_cloud):
    """1.1.0 made the Database folder at the end of the first complete backup."""
    library(fake_cloud)
    run(ctx, fake_cloud)
    shutil.rmtree(ctx.backup / "Database")
    next(ctx.backup.rglob("IMG_0003.MOV")).unlink()
    res = run(ctx, fake_cloud, SyncMode.FULL)
    assert res.outcome == Outcome.SUCCESS, res.message
    assert ctx.media.counts_by_status() == {"completed": 5}


def test_a_folder_with_other_files_of_the_same_name_is_not_taken_for_the_backup(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    shutil.rmtree(ctx.backup / "Database")
    for path in [p for p in ctx.backup.rglob("*") if p.is_file()]:
        path.write_bytes(b"something else")
    assert run(ctx, fake_cloud, SyncMode.FULL).outcome == Outcome.DESTINATION_UNAVAILABLE
    assert ctx.media.counts_by_status() == {"completed": 5}
