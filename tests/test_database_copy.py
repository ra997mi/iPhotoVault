"""The database copy in the backup folder is written again when it is out of date, not after
every run: with 100,000 photos it is a 46 MB file, and most runs find nothing new."""

import os
import sqlite3
import time

import pytest

from app.services.sync_engine import SyncMode
from tests.test_sync_engine import ctx, library, run  # noqa: F401

OLD = 1_600_000_000


@pytest.fixture
def copy(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    path = ctx.backup / "Database" / "photovault.db"
    an_hour_ago = time.time() - 3600
    os.utime(path, (an_hour_ago, an_hour_ago))
    return path


def rows(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("SELECT download_status, COUNT(*) FROM media GROUP BY 1").fetchall()
    finally:
        c.close()


def age(path) -> float:
    return time.time() - path.stat().st_mtime


def test_it_is_not_written_again_when_nothing_changed(ctx, fake_cloud, copy):
    assert run(ctx, fake_cloud).outcome.value == "success"
    assert age(copy) > 3000
    assert sorted(p.name for p in copy.parent.iterdir()) == ["photovault.db"]


def test_a_new_photo_is_in_the_copy(ctx, fake_cloud, copy):
    fake_cloud.add("IMG_0100.HEIC", "2026-12-17T09:00:00", size=1500)
    run(ctx, fake_cloud)
    assert rows(copy) == [("completed", 6)]


def test_a_missing_photo_is_in_the_copy(ctx, fake_cloud, copy):
    next(ctx.backup.rglob("IMG_0003.MOV")).unlink()
    run(ctx, fake_cloud, SyncMode.VERIFY)
    assert rows(copy) == [("completed", 4), ("missing", 1)]


def test_a_changed_album_is_in_the_copy(ctx, fake_cloud, copy):
    ctx.media.replace_album_members(1, "New", [1])
    run(ctx, fake_cloud)
    assert age(copy) < 3000


@pytest.mark.parametrize("damage", ["old", "broken", "gone", "empty"])
def test_a_copy_that_cannot_be_trusted_is_written_again(ctx, fake_cloud, copy, damage):
    if damage == "old":
        os.utime(copy, (OLD, OLD))
    elif damage == "gone":
        copy.unlink()
    else:
        copy.write_bytes(b"x" * 5000 if damage == "broken" else b"")
    run(ctx, fake_cloud)
    assert rows(copy) == [("completed", 5)] and age(copy) < 3000
