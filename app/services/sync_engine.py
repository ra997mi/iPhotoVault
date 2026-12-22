"""The backup run: check -> download with icloudpd -> verify and index -> albums -> record.

Modes
- INCREMENTAL: icloudpd stops after N consecutive already-saved items (fast, every 30 min).
- FULL: walks the whole iCloud library (first backup, and whenever files went missing).
- RETRY_FAILED: a full pass; icloudpd fetches whatever is not on disk yet.
- RESCAN: full pass plus re-hashing every file in the backup folder.
- VERIFY: re-hash the local library only, no iCloud access.
- ALBUMS: refresh album membership only.

Resuming after any interruption needs no special state: icloudpd skips files that
already exist and writes new ones to temporary names first, and the indexer only
marks files backed up after verifying them.
"""

from __future__ import annotations

import collections
import contextlib
import enum
import logging
import sqlite3
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from app.config import ACCOUNT_FIELDS
from app.database.connection import Database, utc_now
from app.database.repositories import (UNAVAILABLE_PREFIX, UNREADABLE_PREFIX, AccountRepository,
                                       SettingsRepository, library_marker)
from app.downloader.indexer import IndexResult, LibraryIndexer
from app.downloader.live_recorder import LiveRecorder
from app.downloader.process import IcloudpdProcess
from app.icloud import commands
from app.icloud.locator import IcloudpdInfo, IcloudpdNotFound, locate
from app.icloud.output_parser import LOG_LINE, Ev, Event, Prompt
from app.security.credentials import normalize_apple_id
from app.security.redaction import default_redactor
from app.services.errors import MESSAGES, Outcome
from app.services.health import plural
from app.storage.atomic import cleanup_stale_temp_files
from app.storage.disk import GB, DestinationState, check_destination
from app.storage.layout import LibraryLayout
from app.workers.locks import FileLock

log = logging.getLogger(__name__)

# Built-in iCloud views that are not user albums (album listing skips them).
SMART_ALBUMS = {"All Photos", "Recently Deleted", "Hidden", "Recents", "Library"}
ALBUMS_UNREAD = "Could not read the album list from iCloud."
MIN_FREE_BYTES = 1 * GB
COPY_MAX_AGE_S = 24 * 3600           # the database copy in the backup folder
WRONG_FOLDER_MESSAGE = (
    "This is not your backup folder: there is no iPhotoVault backup in it. Connect the right "
    "drive. If you emptied the folder yourself, choose it again on the Storage page.")
REFUSED_RETRY_S = 3 * 3600           # after Apple's HTTP 503; every try counts against us
REFUSED_MESSAGE = ("Apple is refusing sign-ins from iPhotoVault for now, usually after many in a "
                   "short time. iPhotoVault will try again in about 3 hours.")


INDEXING_RETRY_S = 30 * 60
INDEXING_MESSAGE = ("Apple is still preparing this iCloud Photos library. This can take hours after "
                    "iCloud Photos was turned on. iPhotoVault will try again later.")


class SyncMode(str, enum.Enum):
    INCREMENTAL = "incremental"
    FULL = "full_scan"
    RETRY_FAILED = "retry_failed"
    RESCAN = "rescan"
    VERIFY = "verify"
    ALBUMS = "albums"


@dataclass
class SyncProgress:
    phase: str = "starting"          # starting, downloading, verifying, albums, done
    mode: str = ""
    expected: int | None = None      # items iCloud reports (whole library)
    downloaded: int = 0
    failed: int = 0
    bytes_downloaded: int = 0
    speed_bps: float = 0.0
    current: str = ""
    started_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SyncResult:
    outcome: Outcome
    message: str
    mode: SyncMode
    job_id: int | None = None
    files_found: int = 0
    files_downloaded: int = 0
    files_failed: int = 0
    files_unavailable: int = 0       # iCloud lists them but cannot deliver them: no use retrying
    bytes_downloaded: int = 0
    new_media: int = 0
    errors: list[str] = field(default_factory=list)
    needs_full_scan: bool = False
    low_space: bool = False
    retry_after_s: int = 0           # Apple refuses for now: leave it alone this long
    index: IndexResult | None = None


@dataclass(frozen=True)
class RunPlan:
    """What the check before a run found out."""
    mode: SyncMode                   # a quick check becomes a full one when files may be missing
    apple_id: str
    account_id: int
    layout: LibraryLayout
    settings: object                 # as they were when the run started
    low_space: bool


class SyncEngine:
    def __init__(self, ctx, *, engine: IcloudpdInfo | None = None,
                 on_progress: Callable[[SyncProgress], None] | None = None) -> None:
        self.ctx = ctx
        self._engine = engine
        self.on_progress = on_progress or (lambda p: None)
        self.session_lock = FileLock(ctx.session_dir / ".session.lock")
        self.lock_wait_s = 60.0          # for a sign-in, a stopping backup or a folder copy
        self.progress = SyncProgress()
        self._last_emit = 0.0
        # icloudpd's output is read on its own thread, which must not touch the database
        # or call on_progress (callers publish through a Database made on run()'s thread).
        # Its events wait here until run()'s thread writes them.
        self._queued_events: collections.deque[tuple[int | None, str, str]] = collections.deque()

    # ------------------------------------------------------------- helpers
    def engine(self) -> IcloudpdInfo:
        if self._engine is None:
            self._engine = locate()
        return self._engine

    def _emit(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_emit > 0.5:
            self._last_emit = now
            self.on_progress(SyncProgress(**asdict(self.progress)))

    def _event(self, job_id: int | None, level: str, message: str) -> None:
        self.ctx.sync.add_event(job_id, level, default_redactor.redact(message))

    def _flush_events(self) -> None:
        """Write the events queued by the output-reader thread (call on run()'s thread)."""
        while self._queued_events:
            self._event(*self._queued_events.popleft())

    # ------------------------------------------------------------- main entry
    def run(self, mode: SyncMode, cancel: threading.Event | None = None) -> SyncResult:
        cancel = cancel or threading.Event()
        self.progress = SyncProgress(mode=mode.value, started_at=utc_now())
        self._emit(force=True)
        plan = self._check(mode)
        if isinstance(plan, SyncResult):
            return plan
        self.progress.mode = plan.mode.value
        result, started = self._open_job(plan)
        self._work(plan, result, cancel)
        self._record_ending(plan, result, started, cancelled=cancel.is_set())
        self.progress.phase = "done"
        self._emit(force=True)
        return result

    def _check(self, mode: SyncMode) -> RunPlan | SyncResult:
        """What to do, or why nothing can be done. Records nothing."""
        s = self.ctx.settings
        if not s.backup_folder or (mode != SyncMode.VERIFY and not s.apple_id):
            return SyncResult(Outcome.NOT_CONFIGURED, MESSAGES[Outcome.NOT_CONFIGURED], mode)
        # Only the first backup creates the folder. Later, a folder that is gone means the drive
        # is not there, even when another disk has its letter.
        first = not self.ctx.media.counts_by_status()
        dest = check_destination(s.backup_folder, create=first,
                                 warn_percent=s.storage_warning_percent,
                                 warn_min_bytes=s.storage_warning_min_gb * GB)
        if dest.state in (DestinationState.MISSING, DestinationState.NOT_A_DIRECTORY,
                          DestinationState.NOT_CONFIGURED):
            return SyncResult(Outcome.DESTINATION_UNAVAILABLE, dest.message or
                              MESSAGES[Outcome.DESTINATION_UNAVAILABLE], mode)
        if dest.state == DestinationState.NOT_WRITABLE:
            return SyncResult(Outcome.PERMISSION_DENIED, MESSAGES[Outcome.PERMISSION_DENIED], mode)
        layout = LibraryLayout.from_settings(s.backup_folder, s)
        if not first and not (layout.is_backup() or self._holds_recorded_files(layout)):
            return SyncResult(Outcome.DESTINATION_UNAVAILABLE, WRONG_FOLDER_MESSAGE, mode)
        if mode != SyncMode.VERIFY and dest.free_bytes < MIN_FREE_BYTES:
            return SyncResult(Outcome.DISK_FULL, MESSAGES[Outcome.DISK_FULL], mode)

        apple_id = normalize_apple_id(s.apple_id) if s.apple_id else "local"
        account_id = self.ctx.account_id if self.ctx.account_id is not None \
            else self.ctx.accounts.upsert(apple_id)
        layout.ensure()
        if mode == SyncMode.INCREMENTAL and (not self.ctx.sync.has_completed(
                ["full_scan", "rescan", "retry_failed"]) or self.ctx.sync.has_gap()):
            # The first backup, and the one after an interrupted run, walk the whole library.
            mode = SyncMode.FULL
        return RunPlan(mode, apple_id, account_id, layout, s,
                       low_space=dest.state != DestinationState.OK)

    def _holds_recorded_files(self, layout: LibraryLayout) -> bool:
        """Up to version 1.1.0 only a finished backup made the Database folder. Where every
        backup was cut short, its photos tell that this is the right folder."""
        for row in self.ctx.media.completed_files()[:1000]:
            try:
                if (layout.root / row["local_path"].replace("\\", "/")).stat().st_size == row["file_size"]:
                    return True
            except OSError:
                pass
        return False

    def _open_job(self, plan: RunPlan) -> tuple[SyncResult, str]:
        job_id = self.ctx.sync.create_job(plan.mode.value, plan.account_id)
        self.ctx.sync.set_status(job_id, "running")
        started = utc_now()
        self._event(job_id, "info", f"{plan.mode.value.replace('_', ' ').capitalize()} started")
        if plan.low_space:
            self._event(job_id, "warning", "The backup drive is almost full.")
        return SyncResult(Outcome.SUCCESS, "", plan.mode, job_id, low_space=plan.low_space), started

    def _work(self, plan: RunPlan, result: SyncResult, cancel: threading.Event) -> None:
        """Download, check the files, read the albums. Every error ends up in the result."""
        mode, job_id = plan.mode, result.job_id
        try:
            if mode not in (SyncMode.VERIFY, SyncMode.ALBUMS):
                if self.session_lock.acquire(timeout=self.lock_wait_s):
                    try:
                        self._download(mode, plan.apple_id, plan.account_id, plan.layout, job_id,
                                       cancel, result)
                    finally:
                        self.session_lock.release()
                else:
                    result.outcome = Outcome.BUSY
            # Always index what is on disk, even after a failed or cancelled download,
            # so every completed file is verified and counted.
            if result.outcome not in (Outcome.ENGINE_MISSING, Outcome.DESTINATION_UNAVAILABLE) and not (
                    cancel.is_set() and mode != SyncMode.VERIFY):
                self._check_files(plan, result, cancel)
            if (mode == SyncMode.ALBUMS or (mode in (SyncMode.FULL, SyncMode.RESCAN)
                                            and self.ctx.settings.sync_album_membership)) \
                    and result.outcome in (Outcome.SUCCESS, Outcome.PARTIAL):
                self._albums(plan.apple_id, plan.account_id, plan.layout, job_id, cancel, result)
        except IcloudpdNotFound:
            result.outcome = Outcome.ENGINE_MISSING
        except PermissionError:
            result.outcome = Outcome.PERMISSION_DENIED
        except OSError as exc:
            result.outcome = Outcome.DISK_FULL if getattr(exc, "errno", None) == 28 else Outcome.FAILED
            result.errors.append(str(exc))
            log.exception("Sync failed")
        except Exception as exc:
            result.outcome = Outcome.FAILED
            result.errors.append(f"{type(exc).__name__}: {exc}")
            log.exception("Sync failed")

    def _check_files(self, plan: RunPlan, result: SyncResult, cancel: threading.Event) -> None:
        """Verify and record what is in the backup folder, and report what is wrong with it."""
        self.progress.phase = "verifying"
        self._emit(force=True)
        idx = LibraryIndexer(self.ctx.media, plan.layout, plan.account_id).run(
            full_verify=plan.mode in (SyncMode.RESCAN, SyncMode.VERIFY), cancel=cancel,
            progress=lambda rel, n: self._set_current(rel))
        result.index = idx
        result.new_media += idx.new_files   # plus those recorded during the download
        result.files_found = idx.scanned
        for level, message in _file_problems(idx):
            self._event(result.job_id, level, message)
        result.files_failed += len(idx.not_moved)
        result.needs_full_scan = bool(idx.quarantined or idx.missing)
        if idx.cancelled:
            result.outcome = Outcome.CANCELLED
        elif not plan.layout.is_backup():   # the drive went away, or another took its place
            result.outcome = Outcome.DESTINATION_UNAVAILABLE

    def _record_ending(self, plan: RunPlan, result: SyncResult, started: str, *,
                       cancelled: bool) -> None:
        result.outcome = final_outcome(result.outcome, result.files_failed, cancelled)
        if result.outcome == Outcome.SUCCESS:
            result.message = result.message or _reservations(result)
        result.message = result.message or MESSAGES[result.outcome]
        finished = result.outcome in (Outcome.SUCCESS, Outcome.PARTIAL)

        status = job_status(plan.mode, result.outcome)
        self.ctx.sync.set_status(result.job_id, status,
                                 None if status == "completed" else result.message)
        self.ctx.sync.record_history(
            job_id=result.job_id, started_at=started, completed_at=utc_now(),
            files_found=result.files_found, files_downloaded=result.files_downloaded,
            files_failed=result.files_failed, bytes_downloaded=result.bytes_downloaded,
            succeeded=finished)
        level = "info" if result.outcome in (Outcome.SUCCESS, Outcome.CANCELLED) else "warning"
        self._event(result.job_id, level, f"{result.message} ({result.files_downloaded} downloaded, "
                                          f"{result.files_failed} failed)")
        if finished:
            self._snapshot_database(plan.layout, plan.account_id, plan.settings)

    def _set_current(self, rel: str) -> None:
        self.progress.current = rel
        self._emit()

    # ------------------------------------------------------------- download
    def _download(self, mode: SyncMode, apple_id: str, account_id: int, layout: LibraryLayout,
                  job_id: int, cancel: threading.Event, result: SyncResult) -> None:
        """The whole library, then - if enabled - iCloud's Hidden album into <backup>\\Hidden.

        icloudpd's whole-library listing leaves Hidden out, and naming an album replaces the
        whole library, so Hidden needs a second run. It only runs when the first one ended
        normally: after a sign-in problem, a full disk or a cancel it would fail the same way."""
        self._download_pass(mode, apple_id, account_id, layout, job_id, cancel, result)
        if not self.ctx.settings.include_hidden_in_backups or cancel.is_set():
            return
        first = result.outcome
        if first not in (Outcome.SUCCESS, Outcome.PARTIAL):
            return
        self._download_pass(mode, apple_id, account_id, layout.hidden, job_id, cancel, result,
                            album=commands.HIDDEN_ALBUM)
        if first == Outcome.PARTIAL and result.outcome == Outcome.SUCCESS:
            result.outcome = Outcome.PARTIAL

    def _download_pass(self, mode: SyncMode, apple_id: str, account_id: int, layout: LibraryLayout,
                       job_id: int, cancel: threading.Event, result: SyncResult,
                       album: str | None = None) -> None:
        s = self.ctx.settings
        engine = self.engine()
        temp_suffixes = (commands.TEMP_SUFFIX, ".pvtmp")
        for d in layout.media_dirs():
            cleanup_stale_temp_files(d, temp_suffixes)
        args = commands.download_args(apple_id, self.ctx.session_dir, layout, s,
                                      incremental=mode == SyncMode.INCREMENTAL, album=album)
        flags = {"all_done": False, "auth": None, "net": False, "unavailable": False,
                 "incomplete": False, "planned": False, "cause": False,
                 "last_output": time.monotonic(),
                 "last_dir": layout.photos_dir}
        expected_before = self.progress.expected if album else 0   # passes add up
        self.progress.phase = "downloading"
        self._emit(force=True)

        def on_failure(ev: Event) -> None:
            """icloudpd prints why a file failed and then that it gave up: one failed file."""
            gave_up = ev.kind == Ev.DOWNLOAD_GAVE_UP
            if not flags["cause"]:
                result.files_failed += 1
                self.progress.failed = result.files_failed
            flags["cause"] = not gave_up
            result.errors.append(default_redactor.redact(ev.message))
            self._queued_events.append((job_id, "error", ev.message))

        def on_event(ev: Event) -> None:
            flags["last_output"] = time.monotonic()
            k = ev.kind
            if k == Ev.DOWNLOAD_PLAN:
                flags["planned"] = True
                if ev.data.get("count", "").isdigit():
                    self.progress.expected = expected_before + int(ev.data["count"])
            elif k == Ev.DOWNLOADED:
                flags["cause"] = False
                result.files_downloaded += 1
                self.progress.downloaded = result.files_downloaded
                path = ev.data.get("path", "")
                self.progress.current = Path(path).name
                if path:
                    recorder.add(path)   # checked and recorded in the background
                if "..." not in path:
                    flags["last_dir"] = Path(path).parent
                    try:
                        size = Path(path).stat().st_size
                        result.bytes_downloaded += size
                        self.progress.bytes_downloaded = result.bytes_downloaded
                    except OSError:
                        pass
                # no _emit() here: _watch() reports progress from run()'s thread
            elif k in (Ev.DOWNLOAD_ERROR, Ev.DOWNLOAD_GAVE_UP, Ev.CONNECTION_ERROR):
                on_failure(ev)
                if k == Ev.CONNECTION_ERROR:
                    flags["net"] = True
            elif k == Ev.UNKNOWN_ERROR and flags["planned"]:
                # Before the list of photos these are Apple's answers, some of which icloudpd
                # recovers from. After it, better one "failed" too many than a photo unnoticed.
                on_failure(ev)
            elif k == Ev.ITEM_UNAVAILABLE:
                result.files_unavailable += 1
                self._queued_events.append((job_id, "error", UNAVAILABLE_PREFIX + ev.message))
            elif k in (Ev.AUTH_2FA_REQUIRED, Ev.AUTH_2SA_REQUIRED, Ev.AUTH_NO_SESSION):
                flags["auth"] = Outcome.AUTH_REQUIRED
                proc.stop()   # never sit at a code prompt in the background
            elif k == Ev.AUTH_FAILED:
                flags["auth"] = Outcome.AUTH_FAILED
            elif k in (Ev.SERVICE_UNAVAILABLE, Ev.APPLE_REFUSING):
                flags["unavailable"] = True
                flags["refused"] = flags.get("refused") or k == Ev.APPLE_REFUSING
            elif k == Ev.INDEXING:
                flags["indexing"] = True
            elif k == Ev.LISTING_INCOMPLETE:
                flags["incomplete"] = True
                self._queued_events.append((job_id, "warning", ev.message))
            elif k == Ev.ALL_DONE:
                flags["all_done"] = True
            elif k in (Ev.DISK_FULL, Ev.PERMISSION_DENIED):
                flags["fatal"] = Outcome.DISK_FULL if k == Ev.DISK_FULL else Outcome.PERMISSION_DENIED
                result.errors.append(default_redactor.redact(ev.message))
                proc.stop()   # every following file would fail the same way

        def on_prompt(prompt: Prompt, text: str) -> None:
            flags["auth"] = Outcome.AUTH_REQUIRED
            proc.stop()

        proxy = None
        env = None
        if s.bandwidth_limit_kbps > 0:
            import os
            from app.downloader.throttle_proxy import ThrottleProxy
            proxy = ThrottleProxy(s.bandwidth_limit_kbps).start()
            env = {**os.environ, **proxy.env()}
        proc = IcloudpdProcess(engine.command, args, on_event=on_event, on_prompt=on_prompt, env=env)
        # Files appear in the app while icloudpd is still running (see live_recorder.py).
        recorder = LiveRecorder(self.ctx.paths.database_file, layout, account_id, cancel)
        recorder.start()
        try:
            self._watch(proc, flags, layout, result, cancel, s)
        finally:
            self._flush_events()
            recorder.close()
            result.new_media += recorder.recorded
            if proxy:
                proxy.stop()
        code = proc.returncode if proc.returncode is not None else proc.wait(timeout=30)
        self.progress.speed_bps = 0.0
        for d in layout.media_dirs():
            cleanup_stale_temp_files(d, temp_suffixes)
        stalled = flags.get("stalled", False)
        self._classify(proc, code, flags, stalled, cancel, result, job_id, layout)

    def _watch(self, proc, flags, layout, result, cancel, s) -> None:
        proc.start()
        window: list[tuple[float, int]] = []
        last_in_flight = -1
        while proc.running:
            if cancel.is_set():
                proc.stop()
                break
            now = time.monotonic()
            # Only the folder icloudpd is writing to is checked, so this stays cheap
            # for libraries with hundreds of thousands of files.
            in_flight = _temp_bytes(flags["last_dir"])
            if in_flight != last_in_flight:
                last_in_flight = in_flight
                flags["last_output"] = now   # bytes still arriving: not stalled
            if now - flags["last_output"] > s.download_timeout_s:
                log.warning("No download progress for %ss; stopping icloudpd", s.download_timeout_s)
                flags["stalled"] = True
                proc.stop()
                break
            window.append((now, result.bytes_downloaded + in_flight))
            window[:] = [w for w in window if now - w[0] <= 10]
            if len(window) > 1 and window[-1][0] > window[0][0]:
                self.progress.speed_bps = max(0.0, (window[-1][1] - window[0][1]) /
                                              (window[-1][0] - window[0][0]))
            self._flush_events()
            self._emit()
            proc.wait_exit(0.5)   # wakes as soon as icloudpd exits; cancel is seen within 0.5 s
        proc.wait(timeout=30)

    def _classify(self, proc, code, flags, stalled, cancel, result, job_id, layout) -> None:
        s = self.ctx.settings
        if not check_destination(s.backup_folder).usable or not layout.is_backup():
            # e.g. the USB drive was unplugged during the backup
            result.outcome = Outcome.DESTINATION_UNAVAILABLE
            return
        if cancel.is_set():
            result.outcome = Outcome.CANCELLED
        elif flags.get("fatal"):
            result.outcome = flags["fatal"]
        elif flags["auth"]:
            result.outcome = flags["auth"]
        elif stalled:
            result.outcome = Outcome.STALLED
        elif flags["unavailable"] and not (result.files_downloaded and flags["all_done"]):
            result.outcome = Outcome.ICLOUD_UNAVAILABLE
            if flags.get("refused"):
                result.retry_after_s, result.message = REFUSED_RETRY_S, REFUSED_MESSAGE
        elif flags.get("indexing"):
            result.outcome = Outcome.ICLOUD_UNAVAILABLE
            result.retry_after_s, result.message = INDEXING_RETRY_S, INDEXING_MESSAGE
        elif flags["net"] and not result.files_downloaded and not flags["all_done"]:
            result.outcome = Outcome.OFFLINE
        elif flags["incomplete"]:
            # Ends with exit code 1, but everything on the part of the list it got is saved.
            result.outcome = Outcome.PARTIAL
        elif code == 0:
            result.outcome = Outcome.SUCCESS if not result.files_failed else Outcome.PARTIAL
        else:
            result.outcome = Outcome.FAILED
            tail = [l for l in proc.lines[-5:] if l.strip()]
            result.errors.extend(tail)
            for line in tail:
                self._event(job_id, "error", line)

    # ------------------------------------------------------------- albums
    def _albums(self, apple_id: str, account_id: int, layout: LibraryLayout, job_id: int,
                cancel: threading.Event, result: SyncResult) -> None:
        """Album membership: list each album against an empty folder so icloudpd prints
        every file path in it, then map those paths onto the backup folder."""
        if not self.session_lock.acquire(timeout=self.lock_wait_s):
            return
        try:
            self.progress.phase = "albums"
            self._emit(force=True)
            s = self.ctx.settings
            names: list[str] = []
            refused = threading.Event()

            def on_event(ev: Event) -> None:
                if ev.kind == Ev.APPLE_REFUSING:
                    refused.set()

            listing = IcloudpdProcess(self.engine().command,
                                      commands.list_albums_args(apple_id, self.ctx.session_dir, s),
                                      on_event=on_event, on_prompt=lambda p, t: listing.stop())
            listing.start()
            if _wait_for(listing, 600, cancel) != 0:
                if cancel.is_set():
                    return
                if refused.is_set():
                    self._albums_refused(result, job_id)
                    return
                self._event(job_id, "warning", ALBUMS_UNREAD)
                if result.mode == SyncMode.ALBUMS:       # that was all it had to do
                    result.outcome, result.message = Outcome.FAILED, ALBUMS_UNREAD
                return
            lines = [l.strip() for l in listing.lines]
            if "Albums:" in lines:
                names = [n for n in lines[lines.index("Albums:") + 1:]
                         if n and n not in SMART_ALBUMS and not LOG_LINE.match(n)]
            with tempfile.TemporaryDirectory(prefix="pv-albums-", dir=self.ctx.paths.temp_dir) as tmp:
                empty = Path(tmp)
                tmp_layout = LibraryLayout(empty, layout.separate_videos, layout.separate_live_photos)
                for name in names:
                    if cancel.is_set():
                        return
                    self.progress.current = name
                    self._emit()
                    paths: list[str] = []

                    def on_album_event(ev: Event, paths=paths) -> None:
                        if ev.kind == Ev.PRINTED_PATH:
                            paths.append(ev.data["path"])
                        on_event(ev)

                    proc = IcloudpdProcess(
                        self.engine().command,
                        commands.album_listing_args(apple_id, self.ctx.session_dir, s, name, empty),
                        on_event=on_album_event, on_prompt=lambda p, t: proc.stop())
                    proc.start()
                    if _wait_for(proc, 1800, cancel) != 0:
                        if cancel.is_set():
                            return
                        if refused.is_set():      # every further question counts against us
                            self._albums_refused(result, job_id)
                            return
                        self._event(job_id, "warning", f"Could not list album '{name}'.")
                        continue
                    ids = []
                    for p in paths:
                        try:
                            rel = tmp_layout.relative(Path(p))
                        except ValueError:
                            continue
                        row = self.ctx.media.get_by_local_path(rel)
                        if row:
                            ids.append(row["id"])
                    self.ctx.media.replace_album_members(account_id, name, ids)
            self._event(job_id, "info", f"Album information updated ({len(names)} albums).")
        finally:
            self.session_lock.release()

    def _albums_refused(self, result: SyncResult, job_id: int) -> None:
        """The photos of this run are safe, so only a run for the albums alone has failed."""
        self._event(job_id, "warning", "Apple refused to list more albums for now.")
        result.retry_after_s = REFUSED_RETRY_S
        if result.mode == SyncMode.ALBUMS:
            result.outcome, result.message = Outcome.ICLOUD_UNAVAILABLE, REFUSED_MESSAGE

    # ------------------------------------------------------------- database snapshot
    def _copy_is_current(self, copy: Path, account_id: int) -> bool:
        """True only when the copy itself shows the same files and albums. Written once a day in
        any case, for the history and the settings."""
        try:
            if not 0 <= time.time() - copy.stat().st_mtime < COPY_MAX_AGE_S:
                return False
            with contextlib.closing(sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)) as c:
                return library_marker(c, account_id) == library_marker(self.ctx.db.conn, account_id)
        except (OSError, sqlite3.Error, ValueError):
            return False                 # gone, damaged or on a network path: write it again

    def _snapshot_database(self, layout: LibraryLayout, account_id: int, settings) -> None:
        """Copy the database into the backup folder, holding only this account's records:
        the folder may belong to another family member, who must not see anyone else's."""
        tmp = None
        try:
            dest = layout.database_snapshot_dir / "photovault.db"
            tmp = dest.with_suffix(".db.pvtmp")
            _remove_sqlite_file(tmp)   # left over from an interrupted snapshot
            if self._copy_is_current(dest, account_id):
                return
            self.ctx.db.backup_to(tmp)
            copy = Database(tmp)
            try:
                accounts = AccountRepository(copy)
                for row in accounts.list():
                    if row["id"] != account_id:
                        accounts.delete_account_data(row["id"])
                SettingsRepository(copy).set_many(
                    {name: getattr(settings, name) for name in ACCOUNT_FIELDS})
                with copy.transaction() as c:   # runtime state of the app, not a record
                    c.execute("DELETE FROM worker_commands")
                    c.execute("DELETE FROM worker_state")
                copy.execute("PRAGMA journal_mode = DELETE")   # one self-contained file
                copy.execute("VACUUM")
            finally:
                copy.close()
            tmp.replace(dest)
        except Exception as exc:  # a snapshot failure must never fail the backup
            log.warning("Could not copy the database to the backup folder: %s", exc)
            # The copy may still hold other accounts' records: never leave it behind.
            if tmp is not None:
                try:
                    _remove_sqlite_file(tmp)
                except OSError as cleanup_exc:
                    log.warning("Could not remove the unfinished database copy: %s",
                                cleanup_exc)


def final_outcome(outcome: Outcome, files_failed: int, cancelled: bool) -> Outcome:
    """Only a run that would count as a success can still turn into something less."""
    if outcome != Outcome.SUCCESS:
        return outcome
    return Outcome.CANCELLED if cancelled else Outcome.PARTIAL if files_failed else outcome


def job_status(mode: SyncMode, outcome: Outcome) -> str:
    if outcome == Outcome.PARTIAL and mode in (SyncMode.FULL, SyncMode.RETRY_FAILED, SyncMode.RESCAN):
        return "failed"              # a partial full scan does not count as a completed one
    return {Outcome.SUCCESS: "completed", Outcome.PARTIAL: "completed",
            Outcome.CANCELLED: "cancelled"}.get(outcome, "failed")


def _file_problems(idx: IndexResult) -> list[tuple[str, str]]:
    """(level, message) for the event list."""
    out = []
    if idx.quarantined:
        out.append(("warning", f"{len(idx.quarantined)} damaged file(s) moved to Quarantine; "
                               "they will be downloaded again."))
    if idx.missing:
        out.append(("warning", f"{len(idx.missing)} file(s) are missing from the backup folder; "
                               "they will be downloaded again."))
    if idx.unreadable:
        out.append(("warning", f"{len(idx.unreadable)} file(s) or folder(s) could not be read and were "
                               f"not checked this time, for example {idx.unreadable[0]}"))
        out += [("warning", UNREADABLE_PREFIX + rel) for rel in idx.unreadable[:100]]
    return out + [("error", f"{rel} is damaged but could not be moved to Quarantine. "
                            "Is it open in another program?") for rel in idx.not_moved[:20]]


def _reservations(result: SyncResult) -> str:
    """What a run that went well still has to say; "" when the backup is complete."""
    but, idx = [], result.index
    if n := result.files_unavailable:
        but.append(f"{plural(n, 'item')} could not be saved, because iCloud has no complete file")
    if idx and (n := len(idx.missing)):
        but.append(f"{plural(n, 'file')} {'is' if n == 1 else 'are'} missing from the backup folder")
    if idx and (n := len(idx.unreadable)):
        but.append(f"{plural(n, 'file')} could not be read")
    if not but:
        return ""
    what = "Check" if result.mode == SyncMode.VERIFY else "Backup"
    return f"{what} finished, but {'; '.join(but)}. See Activity for details."


def _wait_for(proc: IcloudpdProcess, timeout_s: float, cancel: threading.Event) -> int | None:
    """Exit code of a listing, or None when it was stopped: too slow, or a pause or shutdown
    (which must not wait for a long album)."""
    deadline = time.monotonic() + timeout_s
    while not proc.wait_exit(0.5):
        if cancel.is_set() or time.monotonic() > deadline:
            proc.stop()
            return None
    return proc.wait(timeout=30)


def _remove_sqlite_file(path: Path) -> None:
    """Remove one of PhotoVault's own temporary database files and its journal files."""
    for p in (path, Path(f"{path}-wal"), Path(f"{path}-shm"), Path(f"{path}-journal")):
        p.unlink(missing_ok=True)


def _temp_bytes(directory: Path) -> int:
    """Bytes in icloudpd's in-flight temp files in one folder (for speed and stall checks)."""
    total = 0
    try:
        for p in Path(directory).glob(f"*{commands.TEMP_SUFFIX}"):
            try:
                total += p.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total
