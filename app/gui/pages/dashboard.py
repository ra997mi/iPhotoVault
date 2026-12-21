"""Home (internally "dashboard"): is my backup safe, is it working, do I need to do anything?"""

from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from app.database.repositories import SyncRepository
from app.gui.update_banner import UpdateBanner
from app.gui.modern import HeroCard, ProgressRing, RecentStrip, add_shadow
from app.gui.widgets import (Page, StatCard, StatusDot, human_bytes, human_time, label,
                             open_path)

STATUS_TEXT = {
    "syncing": ("busy", "Backing up"),
    "idle": ("good", "Your photos are backed up"),
    "paused": ("warn", "Paused"),
    "auth_required": ("bad", "iCloud sign-in needed"),
    "waiting_network": ("warn", "Waiting for internet"),
    "waiting_destination": ("bad", "Backup drive not available"),
    "not_configured": ("warn", "Set up iPhotoVault"),
    "error": ("bad", "Last backup had a problem"),
    "stopped": ("idle", "Background backup is not running"),
}


def idle_text(sync: SyncRepository, last_ok, outcome: str | None) -> tuple[str, str]:
    """What "nothing is running" means for an account's photos."""
    if sync.has_gap():
        return "warn", ("Some files could not be downloaded" if outcome == "partial"
                        else "Last backup did not finish")
    if last_ok is None:
        return "idle", "No backup yet"
    return STATUS_TEXT["idle"]


class DashboardPage(Page):
    """Home: is my backup safe, is it working, do I need to do anything?"""

    def __init__(self, win) -> None:
        super().__init__("Home", "Your iCloud Photos backup at a glance.")
        self.win = win
        self.update_banner = UpdateBanner(win)       # shown only when a new version exists
        self.content.addWidget(self.update_banner)

        banner = HeroCard()
        outer = QHBoxLayout(banner)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(18)
        self.ring = ProgressRing()
        outer.addWidget(self.ring)
        text = QVBoxLayout()
        text.setSpacing(4)
        self.dot = StatusDot()
        self.dot.hide()                       # the ring shows the state
        self.headline = QLabel("Starting…")
        self.headline.setObjectName("HeroTitle")
        text.addWidget(self.headline)
        self.detail = QLabel("")
        self.detail.setObjectName("HeroDetail")
        self.detail.setWordWrap(True)
        text.addWidget(self.detail)
        self.progress = QProgressBar()        # kept for callers; the ring shows progress
        self.progress.setTextVisible(False)
        self.progress.hide()
        outer.addLayout(text, 1)
        self.main_action = QPushButton("Back up now")      # the one main button
        self.main_action.setObjectName("HeroButton")
        self.main_action.clicked.connect(self._main_action)
        outer.addWidget(self.main_action)
        self.fix_button = self.main_action    # older name
        banner.setMinimumHeight(110)
        self.banner = banner
        self.content.addWidget(banner)
        self._action = "sync"

        grid = QGridLayout()
        grid.setSpacing(12)
        self.c_photos = StatCard("Photos")
        self.c_videos = StatCard("Videos")
        self.c_used = StatCard("Backup size")
        self.c_free = StatCard("Free space")
        self.main_cards = [self.c_photos, self.c_videos, self.c_used, self.c_free]
        for i, c in enumerate(self.main_cards):
            grid.addWidget(c, 0, i)
            grid.setColumnStretch(i, 1)
        self.content.addLayout(grid)

        self.recent_box = QWidget()
        rlay = QVBoxLayout(self.recent_box)
        rlay.setContentsMargins(0, 6, 0, 0)
        rlay.setSpacing(8)
        rlay.addWidget(label("Latest photos and videos", wrap=False))
        self.recent = RecentStrip()
        self.recent.opened.connect(lambda: win.go("photos"))
        rlay.addWidget(self.recent)
        self.recent_box.hide()
        self.content.addWidget(self.recent_box)
        win.thumbs.ready.connect(lambda _key: self._show_recent(refresh_only=True))

        # everything else, folded away
        self.details_button = QToolButton()
        self.details_button.setObjectName("Disclosure")
        self.details_button.setCheckable(True)
        self.details_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.details_button.setArrowType(Qt.ArrowType.RightArrow)
        self.details_button.setText("Details")
        self.details_button.toggled.connect(self._toggle_details)
        self.content.addWidget(self.details_button)
        self.details = QWidget()
        dlay = QVBoxLayout(self.details)
        dlay.setContentsMargins(0, 0, 0, 0)
        dlay.setSpacing(12)
        dgrid = QGridLayout()
        dgrid.setSpacing(12)
        self.c_icloud = StatCard("iCloud connection")
        self.c_auth = StatCard("Sign-in")
        self.c_total = StatCard("Files backed up")
        self.c_pending = StatCard("Still to download")
        self.c_failed = StatCard("Failed downloads")
        self.c_last = StatCard("Last successful backup")
        self.c_next = StatCard("Next automatic backup")
        self.c_speed = StatCard("Download speed")
        detail_cards = [self.c_icloud, self.c_auth, self.c_total, self.c_pending,
                        self.c_failed, self.c_last, self.c_next, self.c_speed]
        for i, c in enumerate(detail_cards):
            dgrid.addWidget(c, i // 4, i % 4)
        for col in range(4):
            dgrid.setColumnStretch(col, 1)
        dlay.addLayout(dgrid)
        buttons = QHBoxLayout()
        self.b_retry = QPushButton("Retry failed downloads")
        self.b_full = QPushButton("Check the whole library")
        self.b_full.setToolTip("Compares every photo in iCloud with the backup (slower).")
        self.b_open = QPushButton("Open backup folder")
        for b in (self.b_retry, self.b_full, self.b_open):
            buttons.addWidget(b)
        buttons.addStretch(1)
        dlay.addLayout(buttons)
        self.details.hide()
        self.content.addWidget(self.details)
        glyphs = {"c_icloud": "\uE753", "c_auth": "\uE72E", "c_photos": "\uE91B",
                  "c_videos": "\uE714", "c_total": "\uE896", "c_pending": "\uE823",
                  "c_failed": "\uE783", "c_used": "\uEDA2", "c_free": "\uE74E",
                  "c_last": "\uE930", "c_next": "\uE787", "c_speed": "\uEC4A"}
        for attr, glyph in glyphs.items():
            getattr(self, attr).set_glyph(glyph)
        self.cards = self.main_cards + detail_cards

        # every account's state, shown once a second account is added
        self.family_title = label("Family accounts", wrap=False)
        self.accounts_table = QTableWidget(0, 3)
        self.accounts_table.setHorizontalHeaderLabels(["Account", "Last backup", "Status"])
        self.accounts_table.verticalHeader().setVisible(False)
        self.accounts_table.horizontalHeader().setStretchLastSection(True)
        self.accounts_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.accounts_table.setMaximumHeight(180)
        self.content.addWidget(self.family_title)
        self.content.addWidget(self.accounts_table)
        self.content.addStretch(1)

        c = win.client
        self.b_retry.clicked.connect(lambda: win.request_backup("retry_failed"))
        self.b_full.clicked.connect(lambda: win.request_backup("full_scan"))
        self.b_open.clicked.connect(self._open_folder)
        self._recent_marker = None
        self.apply_look(win.palette_)
        self._show_recent()

    def _toggle_details(self, shown: bool) -> None:
        self.details.setVisible(shown)
        self.details_button.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)

    def _main_action(self) -> None:
        c, action = self.win.client, self._action
        if action == "sync":
            self.win.back_up_now()
        elif action in ("pause", "resume"):
            c.send(action)
        elif action == "_start_worker":
            from app.workers.launcher import ensure_worker_running
            ensure_worker_running(c)
        elif action == "_setup":
            self.win.start_setup(first_run=not self.win.base_ctx.accounts.configured())
        else:
            self.win.go(action)

    def apply_look(self, palette) -> None:
        """Hero colours and card shadows for the current light or dark palette."""
        dark = palette.name == "dark"
        self.banner.set_colors(*(("#0B4F8C", "#1F6FB5") if dark else ("#005FB8", "#3AA0E8")))
        for card in self.cards:
            add_shadow(card, dark)

    def _show_recent(self, refresh_only: bool = False) -> None:
        ctx = self.win.ctx
        root = Path(ctx.settings.backup_folder) if ctx.settings.backup_folder else None
        rows = ctx.media.search(limit=RecentStrip.LIMIT) if root else []
        if refresh_only:
            if rows:
                self.recent.refresh_pixmaps(rows, root, self.win.thumbs)
            return
        self.recent.set_items(rows, root or Path("."), self.win.thumbs)
        self.recent_box.setVisible(bool(rows))

    def account_changed(self) -> None:
        try:
            self.refresh(self.win.client.state())
        except Exception:
            pass   # database closed: the application is shutting down

    def _show_accounts(self, entries: list[dict]) -> None:
        self.family_title.setVisible(len(entries) > 1)
        self.accounts_table.setVisible(len(entries) > 1)
        self.accounts_table.setRowCount(len(entries))
        for i, e in enumerate(entries):
            sync = SyncRepository(self.win.ctx.db, e["id"])
            last_ok = sync.last_successful()
            finished = last_ok["completed_at"] if last_ok else None
            status = STATUS_TEXT.get(e.get("status"), ("idle", e.get("status") or ""))[1]
            if e.get("status") == "idle":
                status = idle_text(sync, last_ok, self._outcome(sync))[1]
            if e.get("queued") and e.get("status") != "syncing":
                status = "Waiting for its turn"
            for k, v in enumerate([e.get("name") or e.get("apple_id", ""),
                                   human_time(finished) if finished else "Never", status]):
                self.accounts_table.setItem(i, k, QTableWidgetItem(v))
        self.accounts_table.resizeColumnsToContents()

    @staticmethod
    def _outcome(sync: SyncRepository) -> str | None:
        """"partial" when the last backup finished but left files behind (also after a restart)."""
        for job in sync.jobs(10):
            if job["job_type"] not in ("verify", "albums", "auth"):
                h = sync.db.query_one("SELECT files_failed FROM sync_history WHERE job_id=?", (job["id"],))
                return "partial" if h and h["files_failed"] and job["status"] != "cancelled" else None
        return None

    def _open_folder(self) -> None:
        folder = self.win.ctx.settings.backup_folder
        if folder:
            open_path(folder)

    def refresh(self, state: dict) -> None:
        self.update_banner.refresh(state)
        ctx = self.win.ctx
        s = ctx.settings
        alive = self.win.client.is_alive()
        entries = state.get("accounts") or []
        self._show_accounts(entries)
        # the account shown: its own status, progress and result when the worker lists it
        mine = next((e for e in entries if e.get("id") == ctx.account_id), None)
        status = (mine or state).get("status", "stopped") if alive else "stopped"
        if not s.apple_id or not s.backup_folder:
            status = "not_configured"
        kind, text = STATUS_TEXT.get(status, ("idle", status))
        prog = state.get("progress") or {}
        if prog.get("account_id") not in (None, ctx.account_id):
            prog = {}                        # another account is backing up
        last = (mine.get("last_result") if mine else state.get("last_result")) or {}
        detail = (mine or state).get("message", "")
        nxt = (mine if mine and "next_run_at" in mine else state).get("next_run_at")
        account = ctx.accounts.get_by_identifier(s.apple_id.lower()) if s.apple_id else None
        # Two switches: Settings > Back up automatically (all accounts) and the account's own
        # "Include in automatic backups". next_run_at is the worker's next run over the
        # included accounts only, so it says nothing about an account that is left out.
        included = bool(account and account["enabled"])
        auto = s.auto_sync and included
        if not s.auto_sync:
            auto_off = "automatic backups are off (Settings)"
        else:
            auto_off = ("this account is not in automatic backups (turn on "
                        "\u201cInclude in automatic backups\u201d on the Account page)")
        if status == "syncing":
            phase = prog.get("phase", "")
            if phase == "verifying":
                text = "Verifying downloaded files"
            elif phase == "albums":
                text = "Reading album information"
            n = prog.get("downloaded", 0)
            detail = f"{n:,} file(s) downloaded this run"
            if prog.get("current"):
                detail += f" · {prog['current']}"
        elif status == "idle":
            last_ok = ctx.sync.last_successful()
            kind, text = idle_text(ctx.sync, last_ok, self._outcome(ctx.sync))
            when = human_time(last_ok["completed_at"]) if last_ok else "not yet"
            plan = (auto_off if not auto else f"next {human_time(nxt)}" if nxt else
                    "next after the backup that is running now")
            detail = f"Last backup {when} · {plan}"
        elif status == "stopped":
            detail = "Backups only run while the background worker is running. It starts automatically when you sign in to Windows."
        if mine and mine.get("queued") and status != "syncing" and alive:
            running = next((e for e in entries if e.get("status") == "syncing"
                            and e.get("id") != ctx.account_id), None)
            if running:
                kind = "busy"
                text = f"Waiting for {running.get('name') or running.get('apple_id')}'s backup to finish"
                detail = "Backups run one at a time. This one starts next."
        self.dot.set(kind)
        self.ring.set_state({"busy": "busy", "good": "ok", "warn": "attention", "bad": "attention"}
                            .get(kind, "idle"), None)
        self.headline.setText(text)
        self.detail.setText(detail)

        paused = state.get("paused", False) or status == "paused"
        action = {"auth_required": ("Sign in", "account"), "not_configured": ("Set up", "_setup"),
                  "waiting_destination": ("Choose folder", "account"),
                  "stopped": ("Start background backup", "_start_worker"),
                  "syncing": ("Pause", "pause")}.get(status)
        if paused and status not in ("stopped", "not_configured"):
            action = ("Resume", "resume")
        self.main_action.setText(action[0] if action else "Back up now")
        self._action = action[1] if action else "sync"
        self.main_action.setEnabled(self._action != "sync" or alive)
        self.b_retry.setEnabled(alive and status != "syncing")
        self.b_full.setEnabled(alive and status != "syncing")
        self.b_open.setEnabled(bool(s.backup_folder))

        auth = account["auth_status"] if account else "signed_out"
        self.c_auth.set({"authenticated": "Signed in", "expired": "Expired", "failed": "Failed",
                         "needs_mfa": "Code needed", "authenticating": "Signing in…"}.get(auth, "Signed out"),
                        human_time(account["last_authenticated"]) if account and account["last_authenticated"] else "")
        conn = {"waiting_network": "Offline", "auth_required": "Sign-in needed"}.get(status)
        self.c_icloud.set(conn or ("Connected" if auth == "authenticated" else "Not connected"),
                          s.apple_id or "No Apple ID set")
        expected = prog.get("expected") or state.get("icloud_items")
        counts = ctx.media.completed_counts_by_type()
        photos = counts.get("photo", 0) + counts.get("raw", 0)
        videos = counts.get("video", 0)
        live = counts.get("live_photo_video", 0)
        self.c_photos.set(f"{photos:,}", f"{counts.get('raw', 0):,} RAW")
        self.c_videos.set(f"{videos:,}", f"+ {live:,} Live Photo videos")
        total = sum(counts.values())
        self.c_total.set(f"{total:,}", "verified with SHA-256")
        if expected:
            pending = max(0, int(expected) - photos - videos)
            self.c_pending.set(f"≈ {pending:,}", f"of {int(expected):,} items in iCloud")
        else:
            self.c_pending.set("—", "known during a full scan")
        by_status = ctx.media.counts_by_status()
        failed_now = by_status.get("failed", 0) + by_status.get("missing", 0)
        self.c_failed.set(f"{last.get('failed', 0) + failed_now:,}", "retried automatically")
        self.b_retry.setVisible(failed_now + last.get("failed", 0) > 0)
        self.c_used.set(human_bytes(ctx.media.total_bytes_stored()))
        if s.backup_folder:
            try:
                du = shutil.disk_usage(s.backup_folder)
                self.c_free.set(human_bytes(du.free), f"of {human_bytes(du.total)}")
            except OSError:
                self.c_free.set("—", "drive not available")
        last_ok = ctx.sync.last_successful()
        self.c_last.set(human_time(last_ok["completed_at"]) if last_ok else "Never")
        self.c_next.set(human_time(nxt) if nxt and auto and status not in ("paused", "auth_required")
                        else "—",
                        f"every {s.sync_interval_minutes} min" if auto else
                        "off for this account" if s.auto_sync else "automatic sync off")
        speed = prog.get("speed_bps", 0) if status == "syncing" else 0
        self.c_speed.set(f"{human_bytes(speed)}/s" if speed else "—")
        if self._recent_marker != (ctx.account_id, total):
            self._recent_marker = (ctx.account_id, total)
            self._show_recent()
