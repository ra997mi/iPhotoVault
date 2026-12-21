import sys
import threading
import time
import xml.etree.ElementTree as ET

import pytest

from app.notifications.notifier import FilteredNotifier, Kind, LogNotifier
from app.paths import AppPaths
from app.scheduler import windows_task
from app.scheduler.schedule import Scheduler
from app.services.app_context import bootstrap
from app.services.errors import Outcome
from app.services.sync_engine import SyncMode
from app.workers.ipc import WorkerClient
from app.workers.worker import AlreadyRunning, WorkerService


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


# ---------------------------------------------------------------- scheduler
def test_scheduler_basic_cycle():
    c = Clock()
    s = Scheduler(clock=c)
    assert s.due() and s.next_mode() == SyncMode.FULL
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    assert not s.due() and s.next_mode() == SyncMode.INCREMENTAL
    c.advance(30 * 60)
    assert s.due()


def test_scheduler_wakes_after_sleep():
    c = Clock()
    s = Scheduler(clock=c)
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    c.advance(10 * 3600)           # laptop slept for 10 hours
    assert s.due()


def test_scheduler_backoff_on_network_errors():
    c = Clock()
    s = Scheduler(clock=c)
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    delays = []
    for _ in range(6):
        s.record(SyncMode.INCREMENTAL, Outcome.OFFLINE)
        delays.append(s.next_run_at - c())
    assert delays[:4] == [60, 120, 240, 480] and max(delays) <= 30 * 60


def test_scheduler_respects_retry_settings():
    c = Clock()
    s = Scheduler(clock=c)
    s.configure(30, 7, retry_base_s=10, max_retries=2)
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    delays = []
    for _ in range(3):
        s.record(SyncMode.INCREMENTAL, Outcome.OFFLINE)
        delays.append(s.next_run_at - c())
    assert delays == [10, 20, 30 * 60]


def test_scheduler_blocks_until_signed_in():
    c = Clock()
    s = Scheduler(clock=c)
    s.record(SyncMode.INCREMENTAL, Outcome.AUTH_REQUIRED)
    c.advance(10 * 3600)
    assert not s.due()
    s.unblock()
    assert s.due()


def test_scheduler_partial_and_missing_need_full_scan():
    c = Clock()
    s = Scheduler(clock=c)
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    s.record(SyncMode.INCREMENTAL, Outcome.PARTIAL)
    assert s.next_mode() == SyncMode.FULL and s.next_run_at - c() == 30 * 60
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    s.record(SyncMode.VERIFY, Outcome.SUCCESS, needs_full_scan=True)
    assert s.next_mode() == SyncMode.FULL and s.next_run_at - c() == 60


def test_scheduler_weekly_full_and_verify():
    c = Clock()
    s = Scheduler(clock=c)
    s.record(SyncMode.FULL, Outcome.SUCCESS)
    s.record(SyncMode.VERIFY, Outcome.SUCCESS)
    c.advance(7 * 24 * 3600 + 1)
    assert s.next_mode() == SyncMode.FULL


def test_scheduler_paused():
    s = Scheduler(clock=Clock())
    s.paused = True
    assert not s.due() and s.seconds_until_due() is None


# ---------------------------------------------------------------- notifications
def test_notifications_filtered_and_deduplicated():
    from app.config import Settings
    settings = Settings(notify_new_media=False)
    log = LogNotifier()
    n = FilteredNotifier(log, lambda: settings)
    n.notify(Kind.OFFLINE, "a", "b")
    n.notify(Kind.OFFLINE, "a", "b")
    n.notify(Kind.NEW_MEDIA, "a", "b")
    assert [k for k, _, _ in log.sent] == [Kind.OFFLINE]
    assert n.resolve(Kind.OFFLINE) and not n.resolve(Kind.OFFLINE)
    n.notify(Kind.OFFLINE, "a", "b")
    assert len(log.sent) == 2


# ---------------------------------------------------------------- worker
@pytest.fixture
def wctx(tmp_path, memory_store, fake_cloud):
    c = bootstrap(AppPaths(tmp_path / "pvdata"), credentials=memory_store, console_logging=False)
    c.settings_service.update(apple_id="me@example.com", backup_folder=str(tmp_path / "Backup"),
                              storage_warning_min_gb=0, storage_warning_percent=1,
                              notify_new_media=True)
    fake_cloud.add("IMG_0001.HEIC", "2025-01-01T00:00:00", size=900)
    fake_cloud.add("IMG_0002.HEIC", "2025-01-02T00:00:00", size=900)
    yield c
    c.close()


def make_worker(ctx, fake_cloud, online=True, clock=None):
    notes = LogNotifier()
    w = WorkerService(ctx, notifier=notes, engine=fake_cloud.engine,
                      online_check=lambda: online if not callable(online) else online(),
                      clock=clock or time.time, startup_delay_s=0)
    w.notes = notes
    return w


def tick_until_idle(w, timeout=60):
    deadline = time.time() + timeout
    w.tick()
    while (w.busy or w._thread is not None) and time.time() < deadline:
        time.sleep(0.1)
        w.tick()
    w.tick()


def test_worker_runs_first_backup_and_reports(wctx, fake_cloud):
    w = make_worker(wctx, fake_cloud)
    tick_until_idle(w)
    state = WorkerClient(wctx.db).state()
    assert state["last_result"]["outcome"] == "success"
    assert state["last_result"]["downloaded"] == 2
    assert state["status"] == "idle" and state["next_run_at"]
    kinds = [k for k, _, _ in w.notes.sent]
    assert Kind.NEW_MEDIA in kinds and Kind.BACKUP_COMPLETED in kinds
    assert wctx.media.counts_by_status() == {"completed": 2}


def test_worker_commands_pause_resume_sync_now(wctx, fake_cloud):
    w = make_worker(wctx, fake_cloud)
    client = WorkerClient(wctx.db)
    client.send("pause")
    w.tick()
    assert client.state()["status"] == "paused"
    assert not w.busy                      # paused: scheduled run does not start
    client.send("sync_now")                # manual run still allowed while paused
    tick_until_idle(w)
    assert client.state()["last_result"]["outcome"] == "success"
    assert client.state()["paused"] is True
    client.send("resume")
    w.tick()
    assert client.state()["paused"] is False


def test_worker_stop_cancels_running_backup(wctx, fake_cloud):
    for i in range(10):
        fake_cloud.add(f"V_{i}.JPG", f"2025-03-{i + 1:02}T00:00:00", size=700)
    fake_cloud.set(delay=0.3)
    w = make_worker(wctx, fake_cloud)
    w.tick()
    assert w.busy
    time.sleep(1.0)
    WorkerClient(wctx.db).send("stop")
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == "cancelled"


def test_worker_offline_then_resumes(wctx, fake_cloud):
    online = {"v": False}
    clock = Clock()
    w = make_worker(wctx, fake_cloud, online=lambda: online["v"], clock=clock)
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["status"] == "waiting_network"
    assert [k for k, _, _ in w.notes.sent] == [Kind.OFFLINE]
    online["v"] = True
    clock.advance(61)
    tick_until_idle(w)
    kinds = [k for k, _, _ in w.notes.sent]
    assert Kind.RESUMED in kinds
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == "success"


def test_worker_auth_expiry_blocks_then_recovers(wctx, fake_cloud):
    fake_cloud.set(session_valid=False)
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["status"] == "auth_required"
    assert Kind.AUTH_EXPIRED in [k for k, _, _ in w.notes.sent]
    calls = len(fake_cloud.calls())
    clock.advance(3600)
    w.tick()
    assert len(fake_cloud.calls()) == calls      # no retries while sign-in is needed
    # user signs in from the GUI
    fake_cloud.set(session_valid=True)
    acc = wctx.accounts.get_by_identifier("me@example.com")
    wctx.accounts.set_auth_status(acc["id"], "authenticated")
    WorkerClient(wctx.db).send("auth_changed")
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == "success"


def test_worker_single_instance_and_shutdown(wctx, fake_cloud):
    w1 = make_worker(wctx, fake_cloud)
    w1.scheduler.paused = True
    t = threading.Thread(target=w1.run_forever, kwargs={"poll_s": 0.1})
    t.start()
    time.sleep(0.5)
    ctx2 = wctx.clone_for_thread()
    w2 = make_worker(ctx2, fake_cloud)
    with pytest.raises(AlreadyRunning):
        w2.run_forever()
    ctx2.close()
    WorkerClient(wctx.db).send("shutdown")
    t.join(10)
    assert not t.is_alive()


def test_worker_restart_recovers_scheduler_from_database(wctx, fake_cloud):
    w = make_worker(wctx, fake_cloud)
    tick_until_idle(w)
    w2 = make_worker(wctx, fake_cloud)
    assert w2.scheduler.last_full_at > 0
    assert w2.scheduler.next_mode() == SyncMode.INCREMENTAL


def test_heartbeat_liveness(wctx, fake_cloud):
    client = WorkerClient(wctx.db)
    assert not client.is_alive()
    make_worker(wctx, fake_cloud)._publish()
    assert client.is_alive()


def test_unknown_command_rejected(wctx):
    with pytest.raises(ValueError):
        WorkerClient(wctx.db).send("delete_icloud")


# ---------------------------------------------------------------- several accounts
def add_family(ctx, fake_cloud, tmp_path):
    """The current account (Dad) plus Sara with her own folder, session and library."""
    from app.services.app_context import adopt_current_account
    fake_cloud.set(users={"sara@example.com": {"assets": [
        {"name": "SARA_0001.HEIC", "date": "2025-03-01T10:00:00", "type": "photo", "size": 1200},
        {"name": "SARA_0002.JPG", "date": "2025-03-02T10:00:00", "type": "photo", "size": 900}]}})
    a = adopt_current_account(ctx)
    ctx.accounts.update_profile(a, display_name="Dad")
    ctx.accounts.set_auth_status(a, "authenticated")
    b = ctx.accounts.upsert("sara@example.com")
    ctx.accounts.update_profile(b, display_name="Sara", backup_folder=str(tmp_path / "SaraBackup"),
                                position=1,
                                session_dir=str(ctx.paths.session_dir / "accounts" / str(b)))
    ctx.accounts.set_auth_status(b, "authenticated")
    return a, b


def tick_until_all_done(w, timeout=60):
    """Like tick_until_idle, but keeps going while another account is due or queued."""
    deadline = time.time() + timeout
    w.tick()
    while (w._thread is not None or w._next_run() is not None) and time.time() < deadline:
        time.sleep(0.1)
        w.tick()


def entries(ctx):
    return {e["id"]: e for e in WorkerClient(ctx.db).state()["accounts"]}


def completed_jobs(ctx, account_id):
    return [j for j in ctx.for_account(account_id).sync.jobs() if j["status"] == "completed"]


def test_worker_backs_up_each_account(wctx, fake_cloud, tmp_path):
    a, b = add_family(wctx, fake_cloud, tmp_path)
    w = make_worker(wctx, fake_cloud)
    assert set(w.schedulers) == {a, b}
    tick_until_all_done(w)
    assert completed_jobs(wctx, a) and completed_jobs(wctx, b)
    assert (tmp_path / "SaraBackup" / "Photos" / "2025" / "2025-03" / "SARA_0001.HEIC").exists()
    accounts = entries(wctx)
    assert set(accounts) == {a, b}
    assert accounts[a]["name"] == "Dad" and accounts[b]["name"] == "Sara"
    assert accounts[b]["apple_id"] == "sara@example.com"
    for aid in (a, b):
        assert accounts[aid]["last_result"]["outcome"] == "success"
        assert accounts[aid]["last_result"]["account_id"] == aid
        assert accounts[aid]["queued"] is False
    state = WorkerClient(wctx.db).state()
    assert state["last_result"]["account_id"] == b          # Sara ran second (position order)
    assert state["progress"]["account_id"] == b and state["progress"]["account_name"] == "Sara"


def test_blocked_account_does_not_stop_others(wctx, fake_cloud, tmp_path, monkeypatch):
    from app.storage import disk
    a, b = add_family(wctx, fake_cloud, tmp_path)
    unplugged = tmp_path / "Unplugged" / "DadBackup"
    wctx.accounts.update_profile(a, backup_folder=str(unplugged))
    real = disk._drive_present
    monkeypatch.setattr(disk, "_drive_present",
                        lambda p: "Unplugged" not in str(p) and real(p))
    w = make_worker(wctx, fake_cloud)
    tick_until_all_done(w)
    assert completed_jobs(wctx, b)
    assert not completed_jobs(wctx, a)
    accounts = entries(wctx)
    assert accounts[a]["status"] == "waiting_destination"
    assert accounts[a]["last_result"]["outcome"] == "destination_unavailable"
    assert accounts[b]["last_result"]["outcome"] == "success"
    assert not unplugged.exists()


def test_sync_now_queues_while_busy(wctx, fake_cloud, tmp_path):
    for i in range(6):
        fake_cloud.add(f"V_{i}.JPG", f"2025-03-{i + 1:02}T00:00:00", size=700)
    fake_cloud.set(delay=0.3)
    a, b = add_family(wctx, fake_cloud, tmp_path)
    w = make_worker(wctx, fake_cloud)
    w.schedulers[b].next_run_at = time.time() + 3600     # Sara is not due by herself
    w.tick()
    assert w.busy and w._running_account == a
    client = WorkerClient(wctx.db)
    client.send("sync_now", {"account_id": b})
    client.send("sync_now", {"account_id": b})          # asked twice: queued once
    w.tick()
    assert w.busy and w._running_account == a           # Dad's backup was not interrupted
    assert entries(wctx)[b]["queued"] is True
    assert list(w._queue) == [(b, SyncMode.FULL)]
    tick_until_all_done(w)
    accounts = entries(wctx)
    assert accounts[a]["last_result"]["outcome"] == "success"
    assert accounts[b]["last_result"]["outcome"] == "success"
    assert accounts[b]["queued"] is False and completed_jobs(wctx, b)


def test_sync_now_without_account_queues_every_account(wctx, fake_cloud, tmp_path):
    a, b = add_family(wctx, fake_cloud, tmp_path)
    w = make_worker(wctx, fake_cloud)
    for sch in w.schedulers.values():
        sch.next_run_at = time.time() + 3600
    WorkerClient(wctx.db).send("sync_now")
    tick_until_all_done(w)
    assert completed_jobs(wctx, a) and completed_jobs(wctx, b)


def test_disabled_account_runs_only_when_asked(wctx, fake_cloud, tmp_path):
    a, b = add_family(wctx, fake_cloud, tmp_path)
    wctx.accounts.update_profile(b, enabled=0)
    w = make_worker(wctx, fake_cloud)
    tick_until_all_done(w)
    assert completed_jobs(wctx, a) and not completed_jobs(wctx, b)
    assert WorkerClient(wctx.db).send("sync_now", {"account_id": b})
    tick_until_all_done(w)
    assert completed_jobs(wctx, b)
    assert len(completed_jobs(wctx, a)) == 1             # Dad was not run again


def test_problem_notices_are_kept_per_account(wctx, fake_cloud, tmp_path):
    fake_cloud.set(session_valid=False)
    a, b = add_family(wctx, fake_cloud, tmp_path)
    w = make_worker(wctx, fake_cloud)
    tick_until_all_done(w)
    auth = [title for k, title, _ in w.notes.sent if k == Kind.AUTH_EXPIRED]
    assert sorted(auth) == ["Dad: iCloud sign-in needed", "Sara: iCloud sign-in needed"]


def test_failed_sign_in_stays_blocked_until_signed_in_again(wctx, fake_cloud):
    from app.services.app_context import adopt_current_account
    a = adopt_current_account(wctx)
    wctx.accounts.set_auth_status(a, "authenticated")
    fake_cloud.set(session_valid=False)
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_idle(w)
    assert wctx.accounts.get(a)["auth_status"] == "expired"
    calls = len(fake_cloud.calls())
    for _ in range(3):
        clock.advance(60)                       # well past the 10 s recovery check
        tick_until_idle(w)
    assert len(fake_cloud.calls()) == calls     # not retried
    assert [k for k, _, _ in w.notes.sent].count(Kind.AUTH_EXPIRED) == 1   # not re-notified
    fake_cloud.set(session_valid=True)
    wctx.accounts.set_auth_status(a, "authenticated")
    clock.advance(60)
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == "success"


def test_sync_now_for_all_skips_disabled_accounts(wctx, fake_cloud, tmp_path):
    a, b = add_family(wctx, fake_cloud, tmp_path)
    wctx.accounts.update_profile(b, enabled=0)
    w = make_worker(wctx, fake_cloud)
    for sch in w.schedulers.values():
        sch.next_run_at = time.time() + 3600
    WorkerClient(wctx.db).send("sync_now")
    tick_until_all_done(w)
    assert completed_jobs(wctx, a) and not completed_jobs(wctx, b)


def test_notifications_name_the_account(wctx, fake_cloud, tmp_path):
    a, b = add_family(wctx, fake_cloud, tmp_path)
    w = make_worker(wctx, fake_cloud)
    tick_until_all_done(w)
    new_media = [(title, text) for k, title, text in w.notes.sent if k == Kind.NEW_MEDIA]
    assert any(title.startswith("Sara: ") or text.startswith("Sara: ") for title, text in new_media)
    assert any(title.startswith("Dad: ") or text.startswith("Dad: ") for title, text in new_media)
    assert all(title.startswith(("Sara: ", "Dad: ")) for _, title, _ in w.notes.sent)


def test_single_account_notifications_have_no_name(wctx, fake_cloud):
    w = make_worker(wctx, fake_cloud)
    tick_until_idle(w)
    assert ("New photos backed up", "2 new photo(s) and video(s) saved.") in \
        [(title, text) for _, title, text in w.notes.sent]


# ---------------------------------------------------------------- Task Scheduler
def test_task_xml_is_valid_and_safe():
    xml = windows_task.build_task_xml("C:\\Program Files\\PhotoVault\\PhotoVault.exe", "--worker",
                                      "C:\\Program Files\\PhotoVault", "PC\\Anna & Co")
    root = ET.fromstring(xml.replace('encoding="UTF-16"', ""))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find(".//t:LogonType", ns).text == "InteractiveToken"
    assert root.find(".//t:RunLevel", ns).text == "LeastPrivilege"
    assert root.find(".//t:RestartOnFailure/t:Count", ns).text == "999"
    assert root.find(".//t:Exec/t:Arguments", ns).text == "--worker"
    assert root.find(".//t:LogonTrigger/t:UserId", ns).text == "PC\\Anna & Co"
    assert root.find(".//t:ExecutionTimeLimit", ns).text == "PT0S"


def test_task_registration_commands(monkeypatch):
    calls = []

    class R:
        returncode = 0
        stdout = "SUCCESS"
        stderr = ""

    def runner(args, **kw):
        calls.append(args)
        return R()

    assert windows_task.register(runner)[0]
    assert calls[-1][:4] == ["schtasks", "/Create", "/TN", windows_task.TASK_NAME]
    assert "/XML" in calls[-1]
    assert windows_task.unregister(runner)[0]
    assert calls[-1][1] == "/Delete"


@pytest.mark.parametrize("ran_as", ["photovault-cli.exe", "PhotoVault.exe"])
def test_installed_worker_always_starts_from_the_windowed_exe(tmp_path, monkeypatch, ran_as):
    """The installer registers the task with photovault-cli.exe (a console program): the
    task and every spawned worker or window must still use PhotoVault.exe, or Windows opens
    an empty console window at every sign-in."""
    from app.workers import launcher
    for name in ("PhotoVault.exe", "photovault-cli.exe"):
        (tmp_path / name).write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / ran_as))
    gui = str(tmp_path / "PhotoVault.exe")
    assert windows_task.worker_command() == (gui, "--worker")
    assert launcher.worker_argv() == [gui, "--worker"]
    assert launcher.gui_argv() == [gui, "--gui"]


def test_never_signed_in_account_waits_for_sign_in(wctx, fake_cloud, tmp_path):
    """A newly added account has no session yet: no backup, no 'sign-in needed' notice,
    until it signs in."""
    from app.services.account_service import AccountService
    from app.services.app_context import adopt_current_account
    a = adopt_current_account(wctx)
    wctx.accounts.set_auth_status(a, "authenticated")
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_all_done(w)
    assert completed_jobs(wctx, a)
    b = AccountService(wctx.accounts, wctx.apple_password_store, wctx.paths,
                       ctx=wctx).add_account("sara@example.com", "Sara", str(tmp_path / "Sara"))
    wctx.accounts.update_profile(b, enabled=1)      # new accounts start with automatic backups off
    client = WorkerClient(wctx.db)
    client.send("accounts_changed")
    tick_until_all_done(w)
    client.send("sync_now")                         # "Back up all"
    tick_until_all_done(w)
    assert not wctx.for_account(b).sync.jobs()
    assert Kind.AUTH_EXPIRED not in [k for k, _, _ in w.notes.sent]
    assert wctx.accounts.get(b)["auth_status"] == "signed_out"
    assert entries(wctx)[b]["status"] == "auth_required"
    fake_cloud.set(users={"sara@example.com": {"assets": []}})
    wctx.accounts.set_auth_status(b, "authenticated")   # she signs in
    clock.advance(60)
    tick_until_all_done(w)
    assert completed_jobs(wctx, b)


def test_no_next_backup_when_everyone_is_switched_off(wctx, fake_cloud):
    from app.services.app_context import adopt_current_account
    from app.workers.ipc import WorkerClient
    a = adopt_current_account(wctx)
    wctx.accounts.update_profile(a, enabled=0)
    w = make_worker(wctx, fake_cloud, clock=Clock())
    tick_until_all_done(w)
    assert WorkerClient(wctx.db).state().get("next_run_at") is None


def test_first_sign_in_is_not_called_again(wctx, fake_cloud, tmp_path):
    from app.notifications.notifier import Kind
    from app.services.account_service import AccountService
    from app.services.app_context import adopt_current_account
    from app.workers.ipc import WorkerClient
    a = adopt_current_account(wctx)
    wctx.accounts.set_auth_status(a, "authenticated")
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_all_done(w)
    b = AccountService(wctx.accounts, wctx.apple_password_store, wctx.paths,
                       ctx=wctx).add_account("sara@example.com", "Sara", str(tmp_path / "Sara"))
    wctx.accounts.update_profile(b, enabled=1)      # the wizard's "Back up automatically"
    WorkerClient(wctx.db).send("accounts_changed")
    tick_until_all_done(w)
    fake_cloud.set(users={"sara@example.com": {"assets": []}})
    wctx.accounts.set_auth_status(b, "authenticated")
    clock.advance(60)
    tick_until_all_done(w)
    resumed = [msg for kind, _, msg in w.notes.sent if kind == Kind.RESUMED]
    assert resumed and not any("again" in m for m in resumed)


# ---------------------------------------------------------------- startup task and updates
class Schtasks:
    def __init__(self, task_exists):
        self.exists, self.calls = task_exists, []

    def __call__(self, args, **kw):
        self.calls.append(args[1])
        code = 0 if args[1] != "/Query" or self.exists else 1
        return type("R", (), {"returncode": code, "stdout": "", "stderr": ""})()


@pytest.mark.skipif(sys.platform != "win32", reason="Task Scheduler")
def test_an_update_renews_the_startup_task_but_never_switches_it_on():
    on, off = Schtasks(True), Schtasks(False)
    assert windows_task.refresh(on)[0] and on.calls == ["/Query", "/Create"]
    assert windows_task.refresh(off)[0] and off.calls == ["/Query"]


def test_setups_choice_shows_in_settings(tmp_path, monkeypatch):
    from app.main import main
    monkeypatch.setattr(windows_task, "apply_setting", lambda enabled: (True, "ok"))
    root = tmp_path / "pv"

    def setting():
        c = bootstrap(AppPaths(root), console_logging=False)
        try:
            return c.settings.start_with_windows
        finally:
            c.close()

    assert main(["--data-dir", str(root), "--init"]) == 0        # Setup's first step
    assert main(["--data-dir", str(root), "--unregister-startup"]) == 0 and setting() is False
    assert main(["--data-dir", str(root), "--register-startup"]) == 0 and setting() is True


def test_updates_from_the_app_do_not_run_the_first_install_steps():
    from pathlib import Path
    iss = Path(__file__).parents[1].joinpath("installer", "PhotoVault.iss").read_text(encoding="utf-8")
    assert 0 < iss.index('Parameters: "--init"') < iss.index('Parameters: "--unregister-startup"')
    lines = [l for l in iss.splitlines() if "register-startup" in l and "Check:" in l]
    assert len(lines) == 2 and all("Check: not IsRelaunch" in l for l in lines)
    assert any("--refresh-startup" in l and l.endswith("Check: IsRelaunch") for l in iss.splitlines())


def test_a_stopped_worker_is_not_alive(wctx, fake_cloud):
    """Setup or a reopened window comes seconds after it stopped: a new one must start."""
    w = make_worker(wctx, fake_cloud)
    w._publish()
    client = WorkerClient(wctx.db)
    assert client.is_alive()
    w._publish(status="stopped")
    assert not client.is_alive()


def test_an_old_shutdown_request_does_not_stop_the_next_worker(wctx, fake_cloud):
    client = WorkerClient(wctx.db)
    client.send("shutdown")
    wctx.db.execute("UPDATE worker_commands SET created_at='2020-01-01T00:00:00+00:00'")
    w = make_worker(wctx, fake_cloud)
    w.schedulers and setattr(w.scheduler, "paused", True)
    t = threading.Thread(target=w.run_forever, kwargs={"poll_s": 0.05})
    t.start()
    time.sleep(1.0)
    assert t.is_alive()
    w.request_shutdown()
    t.join(10)
    assert not t.is_alive()


def test_a_needed_full_scan_survives_a_restart(wctx, fake_cloud):
    w = make_worker(wctx, fake_cloud)
    tick_until_idle(w)
    w.scheduler.full_needed = True
    w._publish()
    assert make_worker(wctx, fake_cloud).scheduler.next_mode() == SyncMode.FULL
