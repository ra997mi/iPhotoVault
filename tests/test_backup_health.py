"""Home, the family table, the tray and --status say the same about a backup, and none of them
calls it complete while a file is missing, unreadable, not delivered or not in the folder."""

import json

import pytest

pytest.importorskip("PySide6")

from app.main import main
from app.services.errors import Outcome
from app.services.health import backup_health
from app.services.relocation import relocate
from app.services.sync_engine import SyncMode
from app.workers.tray_app import tray_status
from tests.test_gui import gctx, window  # noqa: F401
from tests.test_home import home, last_command  # noqa: F401
from tests.test_sync_engine import ctx, library, run  # noqa: F401
from tests.test_worker import make_worker, tick_until_idle, wctx  # noqa: F401


def health(ctx):
    return backup_health(ctx.media, ctx.sync)


def lose(ctx, name):
    path = next(ctx.backup.rglob(name))
    path.unlink()
    return path


@pytest.fixture
def backed_up(ctx, fake_cloud):
    library(fake_cloud)
    assert run(ctx, fake_cloud).outcome == Outcome.SUCCESS
    return ctx


def test_a_complete_backup_is_good(backed_up):
    h = health(backed_up)
    assert (h.kind, h.text, h.missing) == ("good", "Your photos are backed up", 0)


def test_before_the_first_backup(ctx):
    assert health(ctx).text == "No backup yet"


def test_files_deleted_from_the_folder_and_from_icloud(backed_up, fake_cloud):
    lose(backed_up, "IMG_0002.JPG")
    lose(backed_up, "IMG_0004.DNG")
    fake_cloud.set(assets=[a for a in fake_cloud.load()["assets"]
                           if a["name"] not in ("IMG_0002.JPG", "IMG_0004.DNG")])
    res = run(backed_up, fake_cloud, SyncMode.VERIFY)
    assert "2 files are missing" in res.message
    run(backed_up, fake_cloud, SyncMode.FULL)
    h = health(backed_up)
    assert (h.kind, h.text, h.missing, h.can_forget) == ("warn", "2 files are missing", 2, True)
    backed_up.media.requeue_missing()                 # "Retry failed downloads"
    assert health(backed_up).missing == 2             # asking again does not bring them back


def test_a_file_that_is_downloaded_again_is_not_missing(backed_up, fake_cloud):
    lose(backed_up, "IMG_0002.JPG")
    run(backed_up, fake_cloud, SyncMode.VERIFY)
    run(backed_up, fake_cloud, SyncMode.FULL)
    assert health(backed_up).kind == "good"


def test_forgetting_missing_files_keeps_every_other_record(backed_up, fake_cloud):
    lose(backed_up, "IMG_0002.JPG")
    run(backed_up, fake_cloud, SyncMode.VERIFY)
    scoped = backed_up.for_account(backed_up.accounts.list()[0]["id"])
    assert scoped.media.forget_missing() == 1
    assert scoped.media.counts_by_status() == {"completed": 4}
    assert health(scoped).kind == "good"
    assert "IMG_0002.JPG" not in str(list(backed_up.backup.rglob("*")))


def test_items_icloud_cannot_deliver(ctx, fake_cloud):
    library(fake_cloud)
    fake_cloud.set(skip={"IMG_0004.DNG": "no_original"})
    run(ctx, fake_cloud)
    h = health(ctx)
    assert (h.kind, h.text) == ("warn", "1 item could not be saved")


def test_a_new_file_that_cannot_be_read(backed_up, fake_cloud, monkeypatch):
    from app.downloader import indexer, live_recorder
    fake_cloud.add("IMG_0005.JPG", "2026-02-01T09:00:00")
    real = indexer.looks_valid

    def locked(path):
        if path.name == "IMG_0005.JPG":
            raise PermissionError(13, "in use")
        return real(path)

    monkeypatch.setattr(indexer, "looks_valid", locked)
    monkeypatch.setattr(live_recorder, "looks_valid", locked)
    res = run(backed_up, fake_cloud)
    assert "1 file could not be read" in res.message
    assert health(backed_up).text == "1 file could not be checked"
    monkeypatch.undo()
    monkeypatch.setenv("FAKE_ICLOUDPD_STATE", str(fake_cloud.path))
    run(backed_up, fake_cloud)
    assert health(backed_up).kind == "good"


@pytest.mark.parametrize("same_folder", [False, True])
def test_a_new_folder_does_not_hold_the_backup_yet(backed_up, fake_cloud, tmp_path, same_folder):
    if same_folder:                                   # emptied on purpose, then chosen again
        backed_up.backup.rename(tmp_path / "Old")
        backed_up.backup.mkdir()
    relocate(backed_up, str(backed_up.backup if same_folder else tmp_path / "New"),
             copy_existing=False)
    h = health(backed_up)
    assert (h.kind, h.text, h.can_forget) == (
        "warn", "5 files are not in the backup folder yet", False)
    assert run(backed_up, fake_cloud, SyncMode.INCREMENTAL).mode == SyncMode.FULL
    assert health(backed_up).kind == "good"


def test_command_line_folder_change_is_honest_too(backed_up, tmp_path, capsys):
    account = backed_up.accounts.list()[0]["id"]
    backed_up.accounts.update_profile(account, backup_folder=str(backed_up.backup), enabled=1)
    root = str(backed_up.paths.root)
    assert main(["--data-dir", root, "--account", "me@example.com",
                 "--set-backup-folder", str(tmp_path / "New")]) == 0
    capsys.readouterr()
    assert main(["--data-dir", root, "--status"]) == 0
    entry = json.loads(capsys.readouterr().out)["accounts"][0]
    assert entry["backup_state"] == "5 files are not in the backup folder yet"


def test_a_folder_that_already_holds_the_backup_is_good_at_once(backed_up, tmp_path):
    import shutil
    shutil.copytree(backed_up.backup, tmp_path / "Copy")
    relocate(backed_up, str(tmp_path / "Copy"), copy_existing=False)
    assert health(backed_up).kind == "good"


# ------------------------------------------------ the same words everywhere
def test_worker_tells_the_tray(wctx, fake_cloud):
    from app.workers.ipc import WorkerClient
    w = make_worker(wctx, fake_cloud)
    w._publish()
    state = WorkerClient(wctx.db).state()
    assert state["accounts"][0]["health"]["text"] == "No backup yet"
    assert tray_status(state) == "No backup yet"
    tick_until_idle(w)
    state = WorkerClient(wctx.db).state()
    assert state["accounts"][0]["health"]["kind"] == "good"
    assert tray_status(state) == "Up to date"


@pytest.mark.parametrize("names,text", [(["Sara"], "3 files are missing"),
                                        (["Sara", "Dad"], "Sara: 3 files are missing")])
def test_tray_does_not_say_up_to_date(names, text):
    bad = {"kind": "warn", "text": "3 files are missing"}
    good = {"kind": "good", "text": "Your photos are backed up"}
    accounts = [{"name": n, "status": "idle", "health": bad if i == 0 else good}
                for i, n in enumerate(names)]
    assert tray_status({"accounts": accounts, "next_run_at": "2030-01-01T00:00:00+00:00"}) == text


def test_home_offers_to_stop_tracking(home, gctx, monkeypatch):
    win, page = home
    account = win.ctx.account_id
    page.refresh({"status": "idle"})
    assert not page.forget_button.isVisible()
    first = gctx.db.query_one("SELECT MIN(id) FROM media")[0]
    gctx.media.mark_missing(first)
    page.refresh({"status": "idle", "full_needed": [account]})
    assert page.headline.text() == "1 file is missing"
    assert not page.forget_button.isVisible()         # the full scan may still bring it back
    page.refresh({"status": "syncing"})
    assert not page.forget_button.isVisible()
    page.refresh({"status": "idle", "full_needed": []})
    assert page.forget_button.isVisible()

    asked = []
    monkeypatch.setattr("app.gui.pages.dashboard.confirm",
                        lambda parent, title, text: asked.append(text) or len(asked) > 1)
    page.forget_button.click()                        # "No"
    assert gctx.media.get(first) is not None
    page.forget_button.click()                        # "Yes"
    assert gctx.media.get(first) is None
    assert "No file is deleted" in asked[0]
    assert last_command(gctx)[0] == "accounts_changed"
    page.refresh({"status": "idle", "full_needed": []})
    assert page.headline.text() == "Your photos are backed up"
    assert not page.forget_button.isVisible()


@pytest.mark.parametrize("change,title", [
    ({}, "Backup complete"),
    ({"fail_names": ["IMG_0001.HEIC"]}, "Backup finished"),
    ({"skip": {"IMG_0001.HEIC": "no_original"}}, "Backup finished")])
def test_the_notification_claims_no_more_than_was_done(wctx, fake_cloud, change, title):
    fake_cloud.set(**change)
    w = make_worker(wctx, fake_cloud)
    tick_until_idle(w)
    kind, said, text = next(n for n in w.notes.sent if n[0].value == "backup_completed")
    assert said == title
    assert "verified" not in text                     # what is verified is counted elsewhere
