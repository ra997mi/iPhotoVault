"""A backup that was asked for or cut short is finished later, and what the app says about
it is true: pause/resume, interrupted quick checks, manual backups of accounts that are out
of automatic backups, and the tray menu."""

import threading
import time
from pathlib import Path

import pytest

from app.notifications.notifier import Kind
from app.services.app_context import adopt_current_account
from app.services.errors import Outcome
from app.services.sync_engine import SyncEngine, SyncMode
from app.workers.ipc import WorkerClient

from tests.test_worker import (Clock, add_family, completed_jobs, make_worker, tick_until_all_done,  # noqa: F401
                               tick_until_idle, wctx)


def engine_run(ctx, fake_cloud, mode=SyncMode.INCREMENTAL, cancel=None):
    return SyncEngine(ctx, engine=fake_cloud.engine).run(mode, cancel)


def files(ctx, pattern="N_*.JPG"):
    return {p.name for p in Path(ctx.settings.backup_folder).rglob(pattern)}


# ------------------------------------------------ interrupted quick checks
def interrupted_quick_check(ctx, fake_cloud):
    """A finished first backup, then 20 new photos of which only the newest ones arrive."""
    ctx.settings_service.update(incremental_until_found=5, include_hidden_in_backups=False)
    assert engine_run(ctx, fake_cloud).mode == SyncMode.FULL
    for i in range(20):
        fake_cloud.add(f"N_{i:02}.JPG", f"2026-03-{i + 1:02}T00:00:00", size=700)
    fake_cloud.set(delay=0.15)
    cancel = threading.Event()
    folder = Path(ctx.settings.backup_folder)     # read here: the database is per thread

    def stop_when_some_arrived():
        deadline = time.time() + 30
        while len(list(folder.rglob("N_*.JPG"))) < 8 and time.time() < deadline:
            time.sleep(0.02)
        cancel.set()

    t = threading.Thread(target=stop_when_some_arrived)
    t.start()
    res = engine_run(ctx, fake_cloud, cancel=cancel)
    t.join()
    fake_cloud.set(delay=0)
    assert res.outcome == Outcome.CANCELLED and 8 <= len(files(ctx)) < 20


def test_interrupted_quick_check_leaves_no_gap(wctx, fake_cloud):
    """iCloud lists newest first and a quick check stops at photos that are already saved: the
    ones saved before the interruption must not hide the older ones that were not."""
    interrupted_quick_check(wctx, fake_cloud)
    res = engine_run(wctx, fake_cloud)
    assert res.outcome == Outcome.SUCCESS
    assert len(files(wctx)) == 20
    assert engine_run(wctx, fake_cloud).mode == SyncMode.INCREMENTAL    # back to quick checks


def test_quick_check_with_failed_files_is_followed_by_a_full_one(wctx, fake_cloud):
    wctx.settings_service.update(incremental_until_found=5)
    engine_run(wctx, fake_cloud)
    for i in range(8):
        fake_cloud.add(f"N_{i:02}.JPG", f"2026-03-{i + 1:02}T00:00:00", size=700)
    fake_cloud.set(fail_names=["N_00.JPG"])
    assert engine_run(wctx, fake_cloud).outcome == Outcome.PARTIAL
    fake_cloud.set(fail_names=[])
    engine_run(wctx, fake_cloud)            # e.g. after a restart: nothing remembered in memory
    assert "N_00.JPG" in files(wctx)


def test_quick_check_that_got_nothing_stays_quick(wctx, fake_cloud):
    engine_run(wctx, fake_cloud)
    fake_cloud.set(auth="network")
    engine_run(wctx, fake_cloud)
    fake_cloud.set(auth="ok")
    assert engine_run(wctx, fake_cloud).mode == SyncMode.INCREMENTAL


# ------------------------------------------------ "last backup"
def test_verifying_is_not_a_backup(wctx, fake_cloud):
    engine_run(wctx, fake_cloud)
    first = wctx.sync.last_successful()["id"]
    assert engine_run(wctx, fake_cloud, SyncMode.VERIFY).outcome == Outcome.SUCCESS
    assert engine_run(wctx, fake_cloud, SyncMode.ALBUMS).outcome == Outcome.SUCCESS
    assert wctx.sync.last_successful()["id"] == first


def test_back_up_now_always_looks_in_icloud(wctx, fake_cloud):
    """The weekly library check may be due: "Back up now" must still fetch new photos."""
    a = adopt_current_account(wctx)
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_all_done(w)
    w.schedulers[a].last_verify_at = clock.t - 30 * 24 * 3600
    assert w.schedulers[a].next_mode() == SyncMode.VERIFY
    fake_cloud.add("N_01.JPG", "2026-03-01T00:00:00", size=700)
    WorkerClient(wctx.db).send("sync_now", {"account_id": a})
    tick_until_all_done(w)
    assert files(wctx) == {"N_01.JPG"}


# ------------------------------------------------ accounts out of automatic backups
@pytest.fixture
def manual_only(wctx, fake_cloud):
    """One account, left out of automatic backups."""
    a = adopt_current_account(wctx)
    wctx.accounts.set_auth_status(a, "authenticated")
    wctx.accounts.update_profile(a, enabled=0)
    return a


def slow_library(fake_cloud, n=12, delay=0.3):
    for i in range(n):
        fake_cloud.add(f"N_{i:02}.JPG", f"2025-03-{i + 1:02}T00:00:00", size=700)
    fake_cloud.set(delay=delay)


def test_tray_back_up_now_works_for_the_only_account(wctx, fake_cloud, manual_only):
    w = make_worker(wctx, fake_cloud)
    WorkerClient(wctx.db).send("sync_now")          # the tray menu names no account
    tick_until_all_done(w)
    assert completed_jobs(wctx, manual_only)


@pytest.mark.parametrize("off", ["account", "settings"])
def test_paused_manual_backup_goes_on_after_resume(wctx, fake_cloud, manual_only, off):
    if off == "settings":
        wctx.accounts.update_profile(manual_only, enabled=1)
        wctx.settings_service.update(auto_sync=False)
    slow_library(fake_cloud)
    w = make_worker(wctx, fake_cloud)
    client = WorkerClient(wctx.db)
    client.send("sync_now", {"account_id": manual_only})
    w.tick()
    assert w.busy
    time.sleep(1.0)
    client.send("pause")
    tick_until_idle(w)
    assert not w.busy and not completed_jobs(wctx, manual_only)
    fake_cloud.set(delay=0)
    client.send("resume")
    tick_until_all_done(w)
    assert completed_jobs(wctx, manual_only)
    assert client.state()["status"] == "idle"


def test_manual_backup_is_retried_when_the_internet_is_back(wctx, fake_cloud, manual_only):
    """The message says "will try again when you are back online"."""
    online = {"v": False}
    clock = Clock()
    w = make_worker(wctx, fake_cloud, online=lambda: online["v"], clock=clock)
    WorkerClient(wctx.db).send("sync_now", {"account_id": manual_only})
    tick_until_idle(w)
    online["v"] = True
    clock.advance(61)
    tick_until_all_done(w)
    assert len(completed_jobs(wctx, manual_only)) == 1
    clock.advance(24 * 3600)
    tick_until_all_done(w)
    assert len(completed_jobs(wctx, manual_only)) == 1      # once, not from now on


def test_stop_forgets_a_waiting_manual_backup(wctx, fake_cloud, manual_only):
    online = {"v": False}
    clock = Clock()
    w = make_worker(wctx, fake_cloud, online=lambda: online["v"], clock=clock)
    client = WorkerClient(wctx.db)
    client.send("sync_now", {"account_id": manual_only})
    tick_until_idle(w)
    client.send("stop")
    online["v"] = True
    clock.advance(61)
    tick_until_all_done(w)
    assert not completed_jobs(wctx, manual_only)


def test_signing_in_does_not_announce_a_backup_that_will_not_run(wctx, fake_cloud, manual_only):
    wctx.accounts.set_auth_status(manual_only, "expired")
    w = make_worker(wctx, fake_cloud)
    wctx.accounts.set_auth_status(manual_only, "authenticated")
    WorkerClient(wctx.db).send("auth_changed")
    tick_until_all_done(w)
    assert not completed_jobs(wctx, manual_only)
    assert not [m for k, _, m in w.notes.sent if k == Kind.RESUMED and "backing up" in m]


# ------------------------------------------------ pause and restart
def test_pause_also_holds_queued_backups(wctx, fake_cloud, tmp_path):
    slow_library(fake_cloud)
    a, b = add_family(wctx, fake_cloud, tmp_path)
    w = make_worker(wctx, fake_cloud)
    w.schedulers[b].next_run_at = time.time() + 3600
    client = WorkerClient(wctx.db)
    w.tick()
    client.send("sync_now", {"account_id": b})
    w.tick()
    client.send("pause")
    tick_until_idle(w)
    assert not w.busy and not completed_jobs(wctx, b)
    fake_cloud.set(delay=0)
    client.send("resume")
    tick_until_all_done(w)
    assert completed_jobs(wctx, a) and completed_jobs(wctx, b)


def test_restart_with_nothing_running_does_not_repeat_a_later_backup(wctx, fake_cloud):
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_all_done(w)
    WorkerClient(wctx.db).send("restart")
    tick_until_all_done(w)
    done = len(wctx.sync.jobs())
    clock.advance(3600)
    tick_until_all_done(w)
    assert len(wctx.sync.jobs()) == done + 1


def test_missing_engine_is_looked_for_again(wctx, fake_cloud):
    """e.g. antivirus held icloudpd.exe back for a while."""
    from app.scheduler.schedule import Scheduler
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(SyncMode.FULL, Outcome.ENGINE_MISSING)
    assert not s.due()
    clock.advance(s.interval_s + 1)
    assert s.due()


# ------------------------------------------------ the window next to a running backup
def test_opening_the_window_does_not_mark_a_running_backup_as_failed(wctx, fake_cloud):
    from app.services.app_context import bootstrap
    w = make_worker(wctx, fake_cloud)
    w._publish()                                        # the worker's heartbeat
    job = wctx.sync.create_job("full_scan")
    wctx.sync.set_status(job, "running")
    other = bootstrap(wctx.paths, credentials=wctx.credentials, console_logging=False)
    try:
        assert other.sync.jobs(1)[0]["status"] == "running"
    finally:
        other.close()


def test_worker_start_recovers_a_killed_one(wctx, fake_cloud):
    """The previous worker was killed seconds ago, so its heartbeat still looks alive."""
    job = wctx.sync.create_job("full_scan")
    wctx.sync.set_status(job, "running")
    w = make_worker(wctx, fake_cloud)
    w.request_shutdown()
    w.run_forever()
    assert [j["status"] for j in wctx.sync.jobs() if j["id"] == job] == ["failed"]


# ------------------------------------------------ tray
def test_tray_is_honest():
    from app.workers.tray_app import tray_status
    acc = [{"name": "Sara", "status": "idle"}]
    assert tray_status({"accounts": acc, "next_run_at": "2030-01-01T00:00:00+00:00"}) == "Up to date"
    assert tray_status({"accounts": acc, "next_run_at": None}) == "Automatic backups are off"
    offline = [{"name": "Sara", "status": "waiting_network"}]
    assert tray_status({"accounts": offline, "next_run_at": None}) == "Waiting for the internet"
