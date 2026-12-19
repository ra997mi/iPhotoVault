"""The worker's update agent: checks GitHub for a newer release once a day.

Runs inside the background worker, which calls `tick()` every second on its own
thread. The check itself (one HTTPS GET) runs on a short-lived thread that touches
neither the database nor the settings: it only fetches and parses, and the next
`tick()` publishes the result in worker_state and sends the tray notice.

worker_state keys:
- ``update_available``: dict (version, notes, page_url, installable, setup_url,
  setup_name, sums_url, sig_url) or None.
- ``update_checked_at``: ISO-8601 UTC time of the last successful check.
- ``update_check_error``: short reason the last check failed, or None.
- ``update_notified``: the last version a tray notice was sent for.

Installing (only after the user's click, command ``install_update``): the request is kept
in ``update_pending`` so it survives the window closing and the worker restarting. When no
backup runs, a short-lived thread downloads SHA256SUMS.txt, its signature and the Setup to
``Temp\\Updates``, proves them (`app.updates.verify`), and the next tick starts the Setup
silently and asks the worker to exit. Nothing unproven is ever started; on any failure the
downloads are deleted.

- ``update_pending``: dict (version, stop_backup) or None.
- ``update_progress``: dict (stage: waiting|downloading|verifying|installing, done, total)
  or None.
- ``update_error``: why the last install did not happen, or None.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

import requests

from app import __version__
from app.updates import keys as update_keys
from app.updates.download import (DownloadCancelled, DownloadError, UpdateCheckError, download,
                                  fetch_json, install_kind)
from app.updates.release import RELEASES_API, Release, latest_release, parse_version
from app.updates.verify import VerifyError, check_setup, verify_sums
from app.workers.ipc import WorkerChannel
from app.workers.launcher import spawn

log = logging.getLogger(__name__)

CHECK_INTERVAL_S = 24 * 3600
RETRY_AFTER_ERROR_S = 3600      # a failed check (offline, rate limit) is tried again after this
SETTING_RECHECK_S = 60          # with the setting off, look at it again after this

NOTICE_TITLE = "iPhotoVault {version} is available"
NOTICE_TEXT = "Open iPhotoVault to see what's new and update."
FAILED_TITLE = "Update not installed"
UNFINISHED = "The update did not finish installing"
SETUP_ARGS = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"]
CANCELLED = object()            # install thread result: the user cancelled


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _epoch(iso: Any) -> float | None:
    if not isinstance(iso, str) or not iso:
        return None
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return None


class UpdateAgent:
    def __init__(self, ctx, channel: WorkerChannel, notify: Callable[[str, str], None], *,
                 clock: Callable[[], float] = time.time, get=requests.get,
                 kind: str | None = None, current: str = __version__,
                 keys: Sequence[str] | None = None,
                 launch: Callable[[list[str]], Any] = spawn) -> None:
        self.ctx = ctx
        self.channel = channel
        self.notify = notify
        self.clock = clock
        self.get = get
        self.kind = kind if kind is not None else install_kind()
        self.current = current
        self.keys = keys
        self.launch = launch
        self._check_thread: threading.Thread | None = None
        self._result: tuple[Release | None, str | None] | None = None
        self._next_try: float | None = None    # in memory only: after an error / setting off
        # installing
        self.updates_dir = ctx.paths.root / "Temp" / "Updates"
        self.exit_requested = False             # Setup started: the worker must exit
        self._install_thread: threading.Thread | None = None
        self._install_result: Any = None        # Path, CANCELLED, or an error message
        self._cancel = threading.Event()
        self._progress: dict | None = None      # written by the install thread
        self._published_progress: Any = ()
        self._stop_asked = False
        stored = self._stored()
        self._last_check = _epoch(stored.get("update_checked_at"))
        self._notified = stored.get("update_notified")
        self._drop_stale_offer(stored.get("update_available"))
        self._pending: dict | None = None
        self._pending_offer: dict | None = None
        self._restore_pending(stored.get("update_pending"))

    # ------------------------------------------------------------ public
    def tick(self, backup_running: bool) -> None:
        """Called every worker tick. Never blocks and never raises."""
        try:
            self._collect()
            now = self.clock()
            if self.kind != "source" and self._due(now):
                if self.ctx.settings.check_for_updates:
                    self._start()
                else:
                    self._next_try = now + SETTING_RECHECK_S
        except Exception:
            log.exception("Update check step failed")
        try:
            self._install_step(backup_running)
        except Exception:
            log.exception("Update install step failed")
            try:
                self._fail("The update could not be installed")
            except Exception:
                log.exception("Could not record the failed update")

    def request_install(self, version: str, stop_backup: bool) -> str:
        """The user clicked Update now (command ``install_update``)."""
        offer = self._stored().get("update_available")
        if (self.kind != "installed" or not isinstance(offer, dict)
                or offer.get("version") != version or not offer.get("installable")
                or self.exit_requested):
            return "not_available"          # only an installed copy updates itself
        if self._pending is not None:
            # already on its way (another version is not started beside it)
            return "ok" if self._pending["version"] == version else "not_available"
        self._drop_finished_install()
        self._pending = {"version": version, "stop_backup": bool(stop_backup)}
        self._pending_offer = offer
        self._stop_asked = False
        self._cancel.clear()
        self.channel.publish(update_pending=self._pending, update_error=None,
                             update_progress={"stage": "waiting", "done": 0, "total": 0})
        self._published_progress = ("waiting", 0, 0)
        log.info("Update to %s requested", version)
        return "ok"

    def cancel(self) -> None:
        """Command ``cancel_update``: stop waiting or downloading (not once Setup runs)."""
        if self._pending is None or self.exit_requested:
            return
        self._cancel.set()
        if not self._installing:                # else the thread stops; the next tick clears up
            self._drop_finished_install()
            self._delete_downloads()
            self._clear_pending()
        log.info("Update cancelled")

    def holds_backups(self) -> bool:
        """While an update is pending the worker starts no new backup."""
        return self._pending is not None or self.exit_requested

    def wants_backup_stopped(self) -> bool:
        """True once after the user chose "Stop the backup and update now"."""
        if self._pending is not None and self._pending["stop_backup"] and not self._stop_asked:
            self._stop_asked = True
            return True
        return False

    def cleanup_leftovers(self) -> None:
        """At worker start: delete old downloads (never those of a pending update)."""
        if self._pending is None:
            self._delete_downloads()

    def rebind(self, ctx, channel: WorkerChannel) -> None:
        """The worker moved to its own thread with its own database connection."""
        self.ctx, self.channel = ctx, channel

    def check_now(self) -> None:
        """Check at once (command ``check_updates``), even with the setting off."""
        try:
            self._start()
        except Exception:
            log.exception("Could not start the update check")

    # ------------------------------------------------------------ checking
    def _due(self, now: float) -> bool:
        if self._checking:
            return False
        if self._next_try is not None and now < self._next_try \
                and self._next_try - now <= RETRY_AFTER_ERROR_S:
            return False
        last = self._last_check
        return last is None or last > now or now - last >= CHECK_INTERVAL_S

    @property
    def _checking(self) -> bool:
        return self._check_thread is not None and self._check_thread.is_alive()

    def _start(self) -> None:
        if self._checking or self._result is not None:
            return
        current, get = self.current, self.get
        self._check_thread = threading.Thread(target=self._run_check, args=(current, get),
                                              name="update-check", daemon=True)
        self._check_thread.start()

    def _run_check(self, current: str, get) -> None:
        """On the check thread: no database, no settings."""
        try:
            payload = fetch_json(RELEASES_API, get=get)
            self._result = (latest_release(payload, current), None)
        except UpdateCheckError as exc:
            self._result = (None, str(exc) or "Could not check for updates")
        except Exception:
            log.exception("Update check failed")
            self._result = (None, "Could not check for updates")

    def _collect(self) -> None:
        """On the worker thread: publish a finished check."""
        if self._result is None or self._checking:
            return
        release, error = self._result
        now = self.clock()
        if error is not None:
            log.info("Update check failed: %s", error)
            self.channel.publish(update_check_error=error)
            self._result = None
            self._next_try = now + RETRY_AFTER_ERROR_S
            return
        offer = self._offer(release) if release is not None else None
        values: dict[str, Any] = {"update_available": offer, "update_checked_at": _iso(now),
                                  "update_check_error": None}
        if release is not None and release.version != self._notified and self._pending is None:
            values["update_error"] = None       # an old failure is not shown for a new version
        # Publish first: if the database is busy the result is kept for the next tick.
        self.channel.publish(**values)
        self._result = None
        self._last_check = now
        self._next_try = None
        if release is None:
            log.info("No newer release than %s", self.current)
            return
        log.info("Update available: %s", release.version)
        if release.version != self._notified:
            self._notified = release.version
            self.channel.publish(update_notified=release.version)
            try:
                self.notify(NOTICE_TITLE.format(version=release.version), NOTICE_TEXT)
            except Exception:
                log.exception("Could not show the update notice")

    def _offer(self, release: Release) -> dict:
        return {**asdict(release), "installable": self.kind == "installed"}

    # ------------------------------------------------------------ installing
    @property
    def _installing(self) -> bool:
        return self._install_thread is not None and self._install_thread.is_alive()

    def _install_step(self, backup_running: bool) -> None:
        if self._pending is None or self.exit_requested:
            return
        if self._installing:
            self._publish_progress()
            return
        if self._install_thread is not None:            # finished: handle its result
            result, self._install_thread = self._install_result, None
            self._install_result = None
            if result is CANCELLED or self._cancel.is_set():   # cancelled while verifying
                self._delete_downloads()
                self._clear_pending()
            elif isinstance(result, Path):
                self._launch(result)
            else:
                self._fail(result or "The update could not be installed")
            return
        if backup_running:
            self._progress = {"stage": "waiting", "done": 0, "total": 0}
            self._publish_progress()
            return
        self._start_install()

    def _start_install(self) -> None:
        offer = dict(self._pending_offer or {})
        keys = tuple(self.keys) if self.keys is not None else tuple(update_keys.PUBLIC_KEYS)
        self._cancel.clear()
        self._progress = {"stage": "downloading", "done": 0, "total": 0}
        self._publish_progress()
        self._install_thread = threading.Thread(
            target=self._run_install, args=(offer, self.updates_dir, keys, self.get, self._cancel),
            name="update-install", daemon=True)
        self._install_thread.start()

    def _run_install(self, offer: dict, folder: Path, keys: tuple, get, cancel) -> None:
        """On the install thread: no database, no settings."""
        try:
            sums_file = download(offer["sums_url"], folder / "SHA256SUMS.txt", cancel=cancel,
                                 progress=lambda d, t: None, get=get)
            sig_file = download(offer["sig_url"], folder / "SHA256SUMS.txt.sig", cancel=cancel,
                                progress=lambda d, t: None, get=get)
            sums = verify_sums(sums_file.read_bytes(), sig_file.read_text("ascii", "replace"), keys)

            def progress(done: int, total: int) -> None:
                self._progress = {"stage": "downloading", "done": done, "total": total}

            setup = download(offer["setup_url"], folder / offer["setup_name"], cancel=cancel,
                             progress=progress, get=get)
            self._progress = {"stage": "verifying", "done": 0, "total": 0}
            check_setup(setup, sums, offer["setup_name"])
            self._install_result = setup
        except DownloadCancelled:
            self._install_result = CANCELLED
        except (DownloadError, VerifyError) as exc:
            self._install_result = str(exc) or "The update could not be installed"
        except Exception:
            log.exception("Update download failed")
            self._install_result = "The update could not be installed"

    def _drop_finished_install(self) -> None:
        """Forget an install thread whose result was never handled (it is stale)."""
        if not self._installing:
            self._install_thread = None
            self._install_result = None

    def _launch(self, setup: Path) -> None:
        self.channel.publish(update_progress={"stage": "installing", "done": 0, "total": 0})
        try:
            self.launch([str(setup), *SETUP_ARGS])
        except Exception:
            log.exception("Could not start the installer")
            self._fail("Could not start the installer")
            return
        log.info("Installer for %s started; the worker exits", self._pending["version"])
        self.exit_requested = True

    def _publish_progress(self) -> None:
        p = self._progress
        key = (p["stage"], p["done"], p["total"]) if p else None
        if key != self._published_progress:
            self.channel.publish(update_progress=p)
            self._published_progress = key

    def _fail(self, reason: str) -> None:
        log.warning("Update not installed: %s", reason)
        self._delete_downloads()
        self._clear_pending(error=reason)
        try:
            self.notify(FAILED_TITLE, reason)
        except Exception:
            log.exception("Could not show the update notice")

    def _clear_pending(self, error: str | None = None) -> None:
        self._pending = self._pending_offer = self._progress = None
        self._published_progress = None
        self.channel.publish(update_pending=None, update_progress=None, update_error=error)

    def _delete_downloads(self) -> None:
        if not self.updates_dir.is_dir():
            return
        for f in self.updates_dir.iterdir():
            try:
                if f.is_file():
                    f.unlink()
            except OSError:
                log.warning("Could not delete %s", f)

    def _restore_pending(self, pending: Any) -> None:
        """A pending update from before a restart carries on, unless it is no longer valid."""
        if pending is None:
            return
        stored = self._stored()
        offer = stored.get("update_available")
        stage = (stored.get("update_progress") or {}).get("stage") \
            if isinstance(stored.get("update_progress"), dict) else None
        if stage == "installing" and isinstance(offer, dict):
            # Setup was started but this version is still here: it failed or was stopped.
            # Never start it again by itself (that could loop at every start).
            log.warning("The update to %s did not finish installing",
                        pending.get("version") if isinstance(pending, dict) else "?")
            self.channel.publish(update_pending=None, update_progress=None,
                                 update_error=UNFINISHED)
            return
        if (self.kind == "installed" and isinstance(pending, dict) and isinstance(offer, dict)
                and offer.get("installable") and offer.get("version") == pending.get("version")):
            self._pending = {"version": pending["version"],
                             "stop_backup": bool(pending.get("stop_backup"))}
            self._pending_offer = offer
        else:
            self.channel.publish(update_pending=None, update_progress=None)

    # ------------------------------------------------------------ start-up
    def _stored(self) -> dict[str, Any]:
        keys = ("update_available", "update_checked_at", "update_notified", "update_pending",
                "update_progress")
        rows = self.ctx.db.query_all(
            f"SELECT key, value FROM worker_state WHERE key IN ({','.join('?' * len(keys))})", keys)
        out: dict[str, Any] = {}
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value"])
            except (TypeError, ValueError):
                pass
        return out

    def _drop_stale_offer(self, offer: Any) -> None:
        """An offer for a version this copy already has (it was installed) is cleared."""
        if offer is None:
            return
        version = offer.get("version") if isinstance(offer, dict) else None
        found = parse_version("v" + version) if isinstance(version, str) else None
        have = parse_version("v" + self.current)
        if found is None or have is None or found <= have:
            self.channel.publish(update_available=None)
