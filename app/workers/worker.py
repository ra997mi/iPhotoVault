"""Background worker: schedules backups, runs them, reports to the GUI, sends notifications.

Runs as its own process (started at Windows sign-in by Task Scheduler), so backups
continue when the PhotoVault window is closed. Only one worker runs at a time.
The control loop never blocks: a backup runs on a separate thread and can be
cancelled at any moment (pause, stop, shutdown).

Every configured, enabled account has its own schedule. Backups run one at a time:
requests from the GUI ("Back up now") first, then the first due account in
`position` order. One account that is blocked (needs a code, drive unplugged) never
holds up the others.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

from app.database.connection import utc_now
from app.database.repositories import MediaRepository, SyncRepository
from app.downloader.process import remove_leftover_folders
from app.icloud.locator import IcloudpdInfo
from app.notifications.notifier import FilteredNotifier, Kind, LogNotifier, Notifier
from app.scheduler.schedule import Scheduler
from app.services.app_context import AppContext, adopt_current_account
from app.services.errors import MESSAGES, Outcome
from app.services.health import backup_health
from app.services.sync_engine import REFUSED_RETRY_S, SyncEngine, SyncMode, SyncResult
from app.storage.atomic import cleanup_stale_temp_files
from app.updates.agent import UpdateAgent
from app.workers.ipc import WorkerChannel
from app.workers.locks import FileLock

log = logging.getLogger(__name__)

MANUAL_MODES = {"full_scan": SyncMode.FULL, "retry_failed": SyncMode.RETRY_FAILED,
                "rescan": SyncMode.RESCAN, "verify": SyncMode.VERIFY, "albums": SyncMode.ALBUMS}
ICLOUD_HOSTS = (("www.icloud.com", 443), ("p01-ckdatabase.icloud.com", 443))
AUTH_BLOCKING = ("expired", "failed", "needs_mfa")
# A backup somebody asked for that ends like this is tried again by itself, as the messages
# say, also for an account that is out of automatic backups.
WAITING = {Outcome.OFFLINE, Outcome.ICLOUD_UNAVAILABLE, Outcome.STALLED, Outcome.BUSY,
           Outcome.DESTINATION_UNAVAILABLE, Outcome.AUTH_REQUIRED, Outcome.AUTH_FAILED}


def _never_signed_in(row) -> bool:
    """An account added in the app that has not signed in yet: it has no session, so a
    backup could only fail. (The legacy account, with the shared session folder, may hold a
    session from before accounts were tracked, so it is tried.)"""
    return (row["auth_status"] == "signed_out" and row["last_authenticated"] is None
            and row["session_dir"] is not None)


def default_online_check(timeout: float = 5.0) -> bool:
    for host, port in ICLOUD_HOSTS:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _ts(iso: str | None) -> float:
    if not iso:
        return 0.0
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return 0.0


def _iso(ts: float) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


class AlreadyRunning(RuntimeError):
    pass


class WorkerService:
    def __init__(self, ctx: AppContext, *, notifier: Notifier | None = None,
                 engine: IcloudpdInfo | None = None,
                 online_check: Callable[[], bool] = default_online_check,
                 clock: Callable[[], float] = time.time, startup_delay_s: float = 60,
                 updates: UpdateAgent | None = None) -> None:
        self.ctx = ctx
        self._created_at = utc_now()
        self.channel = WorkerChannel(ctx.db)
        self._notify_target = notifier or LogNotifier()
        # Network problems are shared; every other problem is de-duplicated per account,
        # so one account's unresolved alert never hides another account's.
        self.notifier = FilteredNotifier(self._notify_target, lambda: self.ctx.settings)
        self._account_notifiers: dict[int, FilteredNotifier] = {}
        self.engine = engine
        self.online_check = online_check
        self.clock = clock
        self.instance_lock = FileLock(ctx.paths.root / "worker.lock")
        self.schedulers: dict[int, Scheduler] = {}     # every configured account, position order
        self._enabled: set[int] = set()                # in automatic backups
        self._accounts: dict[int, dict] = {}           # name, apple_id, status, message, last_result
        self._configured_count = 0
        self._no_account = Scheduler(clock=clock)      # used while no account is set up
        self._queue: deque[tuple[int, SyncMode]] = deque()
        self._asked: dict[int, SyncMode] = {}          # requested backups not finished yet
        self._paused = False
        self._first_sign_in: set[int] = set()   # added in the app, waiting for its first sign-in
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._back_online = threading.Event()   # set by the backup's thread, announced by tick()
        self._result: SyncResult | None = None
        self._unclosed: set[int] = set()        # accounts whose last run crashed: close its record
        self._running_mode: SyncMode | None = None
        self._running_account: int | None = None
        self._restart_after = False
        self.shutdown_requested = threading.Event()
        self._status = "idle"
        self._message = ""
        self._last_auth_check = 0.0
        self._seed_schedulers(startup_delay_s)
        self.updates = updates or UpdateAgent(
            ctx, self.channel, lambda title, text: self.notifier.notify(Kind.UPDATE_AVAILABLE, title, text),
            clock=clock)

    # ------------------------------------------------------------- setup
    @property
    def scheduler(self) -> Scheduler:
        """The first account's schedule (with one account: its only schedule)."""
        return next(iter(self.schedulers.values()), self._no_account)

    def _seed_schedulers(self, startup_delay_s: float) -> None:
        state = self.ctx.db.query_one("SELECT value FROM worker_state WHERE key='paused'")
        self._paused = bool(state and state["value"] == "true")
        self._no_account.paused = self._paused
        self._no_account.next_run_at = self.clock() + startup_delay_s
        self._refresh_accounts(startup_delay_s)
        self._apply_settings()

    def _refresh_accounts(self, delay_s: float = 0.0) -> None:
        """One schedule per configured account; only enabled accounts run on schedule, the
        others only when asked. Schedules of accounts that are still there keep their
        state; new accounts get one rebuilt from their job history."""
        rows = self.ctx.accounts.configured()
        if not rows and adopt_current_account(self.ctx) is not None:
            rows = self.ctx.accounts.configured()   # the single account set up in Settings
        self._configured_count = len(rows)
        old, self.schedulers, accounts = self.schedulers, {}, {}
        self._enabled = {row["id"] for row in rows if row["enabled"]}
        for row in rows:
            aid = row["id"]
            self.schedulers[aid] = old.get(aid) or self._new_scheduler(row, delay_s)
            accounts[aid] = {"status": "idle", "message": "", "last_result": None,
                             **self._accounts.get(aid, {}),
                             "name": row["display_name"] or row["account_identifier"],
                             "apple_id": row["account_identifier"]}
        self._accounts = accounts
        for aid in accounts:
            self._update_health(aid)
        self._queue = deque(q for q in self._queue if q[0] in self.schedulers)
        self._asked = {aid: m for aid, m in self._asked.items() if aid in self.schedulers}

    def _update_health(self, account_id: int) -> None:
        """Counts every record, so it is only done when something can have changed."""
        h = backup_health(MediaRepository(self.ctx.db, account_id),
                          SyncRepository(self.ctx.db, account_id))
        self._accounts[account_id]["health"] = {"kind": h.kind, "text": h.text}

    def _new_scheduler(self, row, delay_s: float) -> Scheduler:
        sch = Scheduler(clock=self.clock)
        sync = SyncRepository(self.ctx.db, row["id"])
        full = [sync.last_completed_of(t) for t in ("full_scan", "rescan", "retry_failed")]
        sch.last_full_at = max((_ts(r["completed_at"]) for r in full if r), default=0.0)
        verify = [sync.last_completed_of(t) for t in ("verify", "rescan")]
        sch.last_verify_at = max((_ts(r["completed_at"]) for r in verify if r),
                                 default=sch.last_full_at)
        sch.paused = self._paused
        needed = self.ctx.db.query_one("SELECT value FROM worker_state WHERE key='full_needed'")
        sch.full_needed = bool(needed) and row["id"] in json.loads(needed["value"])
        if row["auth_status"] in AUTH_BLOCKING or _never_signed_in(row):
            sch.blocked_reason = "auth_required"
            if _never_signed_in(row):
                self._first_sign_in.add(row["id"])
        refused = self.ctx.db.query_one("SELECT value FROM worker_state WHERE key='refused_until'")
        until = json.loads(refused["value"]).get(str(row["id"]), 0) if refused else 0
        now = self.clock()
        sch.refused_until = until if now < until <= now + REFUSED_RETRY_S else 0.0
        sch.next_run_at = max(now + delay_s, sch.refused_until)
        return sch

    def _all_schedules(self) -> list[Scheduler]:
        return [*self.schedulers.values(), self._no_account]

    def _apply_settings(self) -> None:
        s = self.ctx.settings
        if not self.schedulers and s.apple_id and s.backup_folder:
            self._refresh_accounts()   # set up since the worker started
        for sch in self._all_schedules():
            sch.configure(s.sync_interval_minutes, s.verify_library_days,
                          s.retry_base_delay_s, s.max_retries)
            if not s.auto_sync and not sch.paused:
                sch.blocked_reason = sch.blocked_reason or "auto_sync_off"
            elif s.auto_sync and sch.blocked_reason == "auto_sync_off":
                sch.blocked_reason = ""
            if sch.blocked_reason == "not_configured" and s.apple_id and s.backup_folder:
                sch.unblock()

    # ------------------------------------------------------------- main loop
    def run_forever(self, poll_s: float = 1.0) -> int:
        if not self.instance_lock.acquire(timeout=0):
            raise AlreadyRunning("The iPhotoVault background worker is already running")
        own_ctx = None
        if self.ctx.db._owner != threading.get_ident():
            # Started on another thread (e.g. by the tray app): use a connection of our own.
            own_ctx = self.ctx = self.ctx.clone_for_thread()
            self.channel = WorkerChannel(self.ctx.db)
            self.updates.rebind(self.ctx, self.channel)
        log.info("Background worker started (pid %s)", os.getpid())
        try:
            # No other worker is running, so nothing is really in progress (a killed worker's
            # heartbeat can still look fresh when bootstrap() checks it).
            self.ctx.media.reset_interrupted()
            self.ctx.sync.abandon_running()
            self.channel.drop_old("shutdown", self._created_at)
            folders = {r["backup_folder"] for r in self.ctx.accounts.configured()}
            folders.add(self.ctx.settings.backup_folder)
            for folder in sorted(f for f in folders if f):
                if os.path.isdir(folder):
                    cleanup_stale_temp_files(folder, (".pvpart", ".pvtmp"))
            remove_leftover_folders()
            self.updates.cleanup_leftovers()
            while not self.shutdown_requested.is_set():
                try:
                    self.tick()
                except Exception:
                    log.exception("Worker loop error")  # keep running; never die on one bad tick
                self.shutdown_requested.wait(poll_s)
        finally:
            self.stop_current(wait=True)
            self._publish(status="stopped")
            self.instance_lock.release()
            if own_ctx is not None:
                own_ctx.close()
            log.info("Background worker stopped")
        return 0

    def request_shutdown(self) -> None:
        self.shutdown_requested.set()
        self._cancel.set()

    def tick(self) -> None:
        self._handle_commands()
        self._apply_settings()
        self._announce_online()
        self._collect_finished()
        self._close_crashed_runs()
        self._check_auth_recovered()
        self._update_step()
        if not self.busy and not self.shutdown_requested.is_set():
            nxt = self._next_run()
            if nxt is not None:
                account_id, mode, manual = nxt
                if manual:
                    self._queue.popleft()
                self._start(account_id, mode, manual=manual)
            elif not self._configured_count and self._no_account.due():
                self._not_configured()
        self._publish()

    def _update_step(self) -> None:
        """The updater: it may ask to stop the running backup (the user chose "update now")
        and, once Setup is started, for the worker to exit so Setup can replace it."""
        self.updates.tick(self.busy)
        if self.updates.wants_backup_stopped() and self.busy:
            self.stop_current()
        if self.updates.exit_requested:
            self.request_shutdown()

    def _next_run(self) -> tuple[int, SyncMode, bool] | None:
        """(account_id, mode, manual) of the backup to run next: a queued request first,
        then one that is waiting to go on, then the first due, unblocked schedule in position
        order. Changes nothing.
        Nothing starts while an update is pending."""
        if self.updates.holds_backups():
            return None
        if self._queue:
            account_id, mode = self._queue[0]
            return account_id, mode, True
        for account_id, mode in self._asked.items():
            sch = self.schedulers[account_id]
            if not self._paused and sch.blocked_reason in ("", "auto_sync_off") \
                    and self.clock() >= sch.next_run_at:
                return account_id, mode, False
        for account_id, sch in self.schedulers.items():
            if account_id in self._enabled and sch.due():
                return account_id, sch.next_mode(), False
        return None

    def _not_configured(self) -> None:
        self._no_account.record(self._no_account.next_mode(), Outcome.NOT_CONFIGURED)
        self._status, self._message = "not_configured", MESSAGES[Outcome.NOT_CONFIGURED]

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------- commands
    def _handle_commands(self) -> None:
        # All waiting commands are taken at once, so one that fails must not end the loop.
        for cid, cmd, payload in self.channel.take_commands():
            log.info("Command received: %s", cmd)
            try:
                result = self._handle(cmd, payload)
            except Exception:
                log.exception("Command %s failed", cmd)
                result = "failed"
            try:
                self.channel.complete(cid, result)      # only a note for the window
            except Exception:
                log.exception("Could not note the result of command %s", cmd)

    def _handle(self, cmd: str, payload: dict) -> str:
        """Carry out one command; returns its result for the window."""
        result = "ok"
        if cmd == "sync_now":   # runs once even while paused; does not un-pause
            result = self._request(payload, None)
        elif cmd in MANUAL_MODES:
            result = self._request(payload, MANUAL_MODES[cmd], retry=cmd == "retry_failed")
        elif cmd == "pause":
            self._set_paused(True)
            self._restart_after = False
            self._asked.update(self._queue)     # go on after "resume"
            self._queue.clear()
            self.stop_current()
            self.channel.publish(paused=True)
        elif cmd == "resume":
            self._set_paused(False)
            for sch in self._all_schedules():
                sch.run_now()
            self.channel.publish(paused=False)
        elif cmd == "stop":
            self._queue.clear()
            self._asked.clear()
            self._restart_after = False
            self.stop_current()
        elif cmd == "restart":
            if self.busy:
                self._restart_after = True
                self.stop_current()
            else:
                result = "nothing is running"
        elif cmd == "auth_changed":
            self._check_auth_recovered(force=True)
        elif cmd in ("reload_settings", "accounts_changed"):
            self._refresh_accounts()
            self._apply_settings()
        elif cmd == "shutdown":
            self.request_shutdown()
        elif cmd == "check_updates":
            self.updates.check_now()
        elif cmd == "install_update":
            result = self.updates.request_install(str(payload.get("version", "")),
                                                  bool(payload.get("stop_backup")))
        elif cmd == "cancel_update":
            self.updates.cancel()
        else:
            result = "unknown"
        return result

    def _request(self, payload: dict, mode: SyncMode | None, *, retry: bool = False) -> str:
        """Queue a backup for the account in the payload (enabled or not), or for every
        account in automatic backups - for all of them when none is.
        mode None ("Back up now") uses each account's next scheduled kind, except that it
        always looks in iCloud, also when the weekly library check is due."""
        account_id = payload.get("account_id")
        if account_id is None:
            targets = [aid for aid in self.schedulers if aid in self._enabled] \
                or list(self.schedulers)
            if not self._configured_count:
                self._not_configured()
        elif account_id in self.schedulers:
            targets = [account_id]
        else:
            return "unknown account"
        blocked = False
        for aid in targets:
            sch = self.schedulers[aid]
            if retry:
                media = MediaRepository(self.ctx.db, aid)
                media.reset_failed()
                media.requeue_missing()
            run_mode = mode or sch.next_mode()
            if mode is None and run_mode == SyncMode.VERIFY:
                run_mode = SyncMode.INCREMENTAL
            if sch.blocked_reason == "auth_required" and run_mode != SyncMode.VERIFY:
                blocked = True
            elif mode is None:
                if aid != self._running_account and all(q[0] != aid for q in self._queue):
                    self._queue.append((aid, run_mode))
            else:
                self._enqueue(aid, run_mode)
        return "blocked: sign in to iCloud first" if blocked else "ok"

    def _enqueue(self, account_id: int, mode: SyncMode) -> None:
        """An account is queued at most once; a later manual mode replaces the earlier one."""
        for i, (queued, _) in enumerate(self._queue):
            if queued == account_id:
                self._queue[i] = (account_id, mode)
                return
        self._queue.append((account_id, mode))

    def _set_paused(self, paused: bool) -> None:
        self._paused = paused
        for sch in self._all_schedules():
            sch.paused = paused
        if not paused and self._status == "paused":
            self._status = "idle"

    def _automatic(self, account_id: int) -> bool:
        """Both switches are on: Settings > Back up automatically, and the account's own."""
        return account_id in self._enabled and self.ctx.settings.auto_sync

    def _settle(self, account_id: int | None, outcome: Outcome) -> None:
        """A requested backup is done with, unless it only waits for something."""
        if outcome in WAITING or (outcome == Outcome.CANCELLED
                                  and (self._paused or self.updates.holds_backups())):
            return
        self._asked.pop(account_id, None)

    def stop_current(self, wait: bool = False) -> None:
        if self.busy:
            self._cancel.set()
            if wait and self._thread:
                self._thread.join(timeout=60)

    # ------------------------------------------------------------- running a backup
    def _set_status(self, account_id: int | None, status: str, message: str | None = None) -> None:
        self._status = status
        if message is not None:
            self._message = message
        info = self._accounts.get(account_id)
        if info is not None:
            info["status"] = status
            if message is not None:
                info["message"] = message

    def _start(self, account_id: int, mode: SyncMode, *, manual: bool) -> None:
        sch = self.schedulers.get(account_id)
        try:
            actx = self.ctx.for_account(account_id)   # settings snapshot on this thread
        except ValueError:
            actx = None
        if sch is None or actx is None:               # removed since it was queued
            self._refresh_accounts()
            return
        s = actx.settings
        if manual:
            self._asked[account_id] = mode
        if not s.apple_id or not s.backup_folder:
            self._settle(account_id, Outcome.NOT_CONFIGURED)
            sch.record(mode, Outcome.NOT_CONFIGURED)
            self._set_status(account_id, "not_configured", MESSAGES[Outcome.NOT_CONFIGURED])
            return
        if sch.blocked_reason == "auth_required" and mode != SyncMode.VERIFY:
            self._set_status(account_id, "auth_required", MESSAGES[Outcome.AUTH_REQUIRED])
            return
        self._cancel = threading.Event()
        self._result = None
        self._running_mode = mode
        self._running_account = account_id
        if mode == SyncMode.VERIFY:                  # others: once the internet is there
            self._show_running()
        log.info("Starting %s backup of account %s (%s)", mode.value, account_id,
                 "manual" if manual else "scheduled")
        name = self._accounts[account_id]["name"]

        def target() -> None:
            # On this thread: without a network the check can take a minute, and the worker
            # must go on showing that it is alive.
            if mode != SyncMode.VERIFY:
                if not self._online(s.connection_timeout_s):
                    self._result = SyncResult(Outcome.OFFLINE, MESSAGES[Outcome.OFFLINE], mode)
                    return
                self._back_online.set()
            tctx = actx.clone_for_thread()
            chan = WorkerChannel(tctx.db)
            try:
                engine = SyncEngine(tctx, engine=self.engine, on_progress=lambda p: chan.publish(
                    progress={**p.to_dict(), "account_id": account_id, "account_name": name}))
                self._result = engine.run(mode, self._cancel)
            except Exception as exc:
                log.exception("Backup crashed")
                self._result = SyncResult(Outcome.FAILED, f"{MESSAGES[Outcome.FAILED]} ({exc})", mode)
                self._unclosed.add(account_id)
            finally:
                tctx.close()

        self._thread = threading.Thread(target=target, name=f"sync-{mode.value}", daemon=True)
        self._thread.start()

    def _show_running(self) -> None:
        self._set_status(self._running_account, "syncing",
                         f"{self._running_mode.value.replace('_', ' ').capitalize()} running")

    def _announce_online(self) -> None:
        if self._back_online.is_set():
            self._back_online.clear()
            self._show_running()
            if self.notifier.resolve(Kind.OFFLINE):     # network state is shared
                self._notify(self._running_account, Kind.RESUMED, "Backup resumed",
                             "Back online - backing up again.")

    def _online(self, timeout: int) -> bool:
        try:
            return self.online_check(timeout)
        except TypeError:          # checks that take no timeout (tests)
            return self.online_check()

    def _collect_finished(self) -> None:
        if self._thread is None or self._thread.is_alive():
            return
        self._thread = None
        res = self._result or SyncResult(Outcome.FAILED, MESSAGES[Outcome.FAILED],
                                         self._running_mode or SyncMode.INCREMENTAL)
        account_id, self._running_account = self._running_account, None
        self._running_mode = None
        self._settle(account_id, res.outcome)
        sch = self.schedulers.get(account_id)
        if sch is not None:
            sch.record(res.mode, res.outcome, needs_full_scan=res.needs_full_scan,
                       retry_after_s=res.retry_after_s, used_icloud=res.job_id is not None)
            if res.outcome in (Outcome.AUTH_REQUIRED, Outcome.AUTH_FAILED):
                # Stays blocked until a real sign-in sets it back to "authenticated".
                self.ctx.accounts.set_auth_status(account_id, "expired")
        status = {Outcome.SUCCESS: "idle", Outcome.PARTIAL: "idle", Outcome.CANCELLED: "idle",
                  Outcome.AUTH_REQUIRED: "auth_required", Outcome.AUTH_FAILED: "auth_required",
                  Outcome.OFFLINE: "waiting_network",
                  Outcome.DESTINATION_UNAVAILABLE: "waiting_destination",
                  Outcome.NOT_CONFIGURED: "not_configured"}.get(res.outcome, "error")
        self._set_status(account_id, status, res.message)
        self._notify_result(account_id, res)
        last_result = {
            "outcome": res.outcome.value, "message": res.message, "mode": res.mode.value,
            "downloaded": res.files_downloaded, "failed": res.files_failed,
            "new_media": res.new_media, "bytes": res.bytes_downloaded, "finished_at": utc_now(),
            "account_id": account_id}
        if account_id in self._accounts:
            self._accounts[account_id]["last_result"] = last_result
            self._update_health(account_id)
        self.channel.publish(last_result=last_result)
        if self._restart_after:
            self._restart_after = False
            if sch is not None and res.outcome == Outcome.CANCELLED:
                self._queue.appendleft((account_id, res.mode))
        if self._paused:
            self._status = "paused"

    def _close_crashed_runs(self) -> None:
        """A run that could not write its own end would stay "running". Tried every tick until
        it works: the database may still be busy."""
        if self.busy:
            return
        for account_id in list(self._unclosed):
            SyncRepository(self.ctx.db, account_id).abandon_running()
            self._unclosed.discard(account_id)
            if account_id in self._accounts:
                self._update_health(account_id)

    def _notify(self, account_id: int | None, kind: Kind, title: str, text: str) -> None:
        """With several accounts, every notification names the account it is about."""
        info = self._accounts.get(account_id)
        if self._configured_count > 1 and info is not None:
            title, text = f"{info['name']}: {title}", f"{info['name']}: {text}"
        self._notifier_for(account_id, kind).notify(kind, title, text)

    def _notifier_for(self, account_id: int | None, kind: Kind | None = None) -> FilteredNotifier:
        if account_id is None or kind == Kind.OFFLINE:
            return self.notifier
        if account_id not in self._account_notifiers:
            self._account_notifiers[account_id] = FilteredNotifier(
                self._notify_target, lambda: self.ctx.settings)
        return self._account_notifiers[account_id]

    def _notify_result(self, account_id: int | None, res: SyncResult) -> None:
        n = self._notifier_for(account_id)

        def notify(kind: Kind, title: str, text: str) -> None:
            self._notify(account_id, kind, title, text)

        o = res.outcome
        if o in (Outcome.AUTH_REQUIRED, Outcome.AUTH_FAILED):
            notify(Kind.AUTH_EXPIRED, "iCloud sign-in needed", res.message)
            return
        if o == Outcome.DESTINATION_UNAVAILABLE:
            notify(Kind.DESTINATION_UNAVAILABLE, "Backup drive not available", res.message)
            return
        if n.resolve(Kind.DESTINATION_UNAVAILABLE):
            notify(Kind.RESUMED, "Backup resumed", "The backup drive is available again.")
        if o == Outcome.OFFLINE:
            notify(Kind.OFFLINE, "Internet connection lost", res.message)
            return
        if res.low_space or o == Outcome.DISK_FULL:
            notify(Kind.STORAGE_LOW, "Backup drive almost full", MESSAGES[Outcome.DISK_FULL]
                   if o == Outcome.DISK_FULL else "Less space is left on the backup drive than "
                                                  "your warning level.")
        else:
            n.resolve(Kind.STORAGE_LOW)
        if o in (Outcome.PERMISSION_DENIED, Outcome.ENGINE_MISSING):
            notify(Kind.DOWNLOAD_FAILED, "Backup could not run", res.message)
        elif o in (Outcome.PARTIAL, Outcome.FAILED, Outcome.STALLED):
            notify(Kind.DOWNLOAD_FAILED, "Some downloads failed", res.message)
        elif o == Outcome.SUCCESS:
            n.resolve(Kind.DOWNLOAD_FAILED)
        if res.new_media and res.mode in (SyncMode.INCREMENTAL, SyncMode.FULL, SyncMode.RETRY_FAILED,
                                          SyncMode.RESCAN):
            notify(Kind.NEW_MEDIA, "New photos backed up",
                   f"{res.new_media} new photo(s) and video(s) saved.")
        if o in (Outcome.SUCCESS, Outcome.PARTIAL) and res.files_downloaded:
            complete = o == Outcome.SUCCESS and res.message == MESSAGES[Outcome.SUCCESS]
            notify(Kind.BACKUP_COMPLETED, "Backup complete" if complete else "Backup finished",
                   f"{res.files_downloaded} file(s) downloaded." + ("" if complete else
                                                                    f" {res.message}"))

    def _check_auth_recovered(self, force: bool = False) -> None:
        blocked = [aid for aid, sch in self.schedulers.items()
                   if sch.blocked_reason == "auth_required"]
        if not blocked:
            return
        now = self.clock()
        if not force and now - self._last_auth_check < 10:
            return
        self._last_auth_check = now
        for account_id in blocked:
            account = self.ctx.accounts.get(account_id)
            if account and account["auth_status"] == "authenticated":
                log.info("iCloud sign-in restored for account %s; resuming backups", account_id)
                self.schedulers[account_id].unblock()
                self._notifier_for(account_id).resolve(Kind.AUTH_EXPIRED)
                first = account_id in self._first_sign_in
                self._first_sign_in.discard(account_id)
                if not self._paused and (self._automatic(account_id) or account_id in self._asked):
                    self._notify(account_id, Kind.RESUMED,
                                 "Backup starting" if first else "Backup resumed",
                                 "Signed in - backing up." if first else "Signed in again - backing up.")
                self._set_status(account_id, "idle")

    # ------------------------------------------------------------- status for the GUI
    def _account_entries(self) -> list[dict]:
        queued = {aid for aid, _ in self._queue}
        out = []
        for account_id, sch in self.schedulers.items():
            info = self._accounts[account_id]
            status = info["status"]
            if not (self.busy and account_id == self._running_account):
                if self._paused:
                    status = "paused"
                elif sch.blocked_reason == "auth_required":
                    status = "auth_required"
            out.append({"id": account_id, "name": info["name"], "apple_id": info["apple_id"],
                        "status": status, "message": info["message"],
                        "last_result": info["last_result"], "health": info["health"],
                        "queued": account_id in queued,
                        "next_run_at": self._next_run_of(account_id)})
        return out

    def _next_run_of(self, account_id: int) -> str | None:
        """When this account's schedule starts its next backup (None: not by itself)."""
        if self.busy and account_id == self._running_account or not self._automatic(account_id):
            return None
        wait = self.schedulers[account_id].seconds_until_due()
        return _iso(self.clock() + wait) if wait is not None else None

    def _publish(self, status: str | None = None) -> None:
        if status:
            self._status = status
        if not self.busy:
            if self._paused:
                self._status = "paused"
            elif self._enabled and all(self.schedulers[aid].blocked_reason == "auth_required"
                                       for aid in self._enabled):
                self._status = "auth_required"
        schedules = [self.schedulers[aid] for aid in self.schedulers if aid in self._enabled]
        # accounts exist but every one is out of automatic backups: no next backup to show
        no_automatic = bool(self.schedulers) and not schedules
        schedules = schedules or [self._no_account]
        waits = [(w, sch) for sch in schedules if (w := sch.seconds_until_due()) is not None]
        wait, next_sch = min(waits, key=lambda x: x[0], default=(None, schedules[0]))
        self.channel.publish(
            heartbeat={"pid": os.getpid(), "at": utc_now()},
            status=self._status, message=self._message, paused=self._paused,
            running_mode=self._running_mode.value if self._running_mode else None,
            next_run_at=_iso(self.clock() + wait) if wait is not None and not self.busy
            and not no_automatic else None,
            next_mode=next_sch.next_mode().value,
            # kept over a restart: files that went missing are only found by a full scan
            full_needed=[aid for aid, sch in self.schedulers.items() if sch.full_needed],
            refused_until={str(aid): sch.refused_until for aid, sch in self.schedulers.items()
                           if sch.refused_until},
            accounts=self._account_entries())
