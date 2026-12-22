"""Home (internally "dashboard"): is my backup safe, is it working, do I need to do anything?"""

from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from app.gui.home_view import HomeFacts, HomeView, account_status, home_view
from app.gui.update_banner import UpdateBanner
from app.gui.modern import HeroCard, ProgressRing, RecentStrip, add_shadow
from app.gui.widgets import (Page, StatCard, StatusDot, human_bytes, human_time, label,
                             confirm, open_path)
from app.services.health import plural
from app.services.library_numbers import NumbersCache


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
        self.forget_button = QPushButton("Stop tracking these")
        self.forget_button.setObjectName("HeroLink")
        self.forget_button.clicked.connect(self._forget_missing)
        self.forget_button.hide()
        text.addWidget(self.forget_button, 0, Qt.AlignmentFlag.AlignLeft)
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
        self.c_last = StatCard("Last backup")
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
        self.told = {"icloud": self.c_icloud, "auth": self.c_auth, "photos": self.c_photos,
                     "videos": self.c_videos, "total": self.c_total, "pending": self.c_pending,
                     "failed": self.c_failed, "used": self.c_used, "last": self.c_last,
                     "next": self.c_next, "speed": self.c_speed}       # filled by home_view()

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
        self._numbers = NumbersCache(win.ctx.db)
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

    def _forget_missing(self) -> None:
        media = self.win.ctx.media
        n = media.count_missing()
        if n and confirm(self, "Stop tracking missing files",
                         f"{plural(n, 'file')} that iPhotoVault backed up earlier can no longer be found "
                         "in the backup folder. Forget them?\n\nNo file is deleted, neither on this PC "
                         "nor in iCloud. A photo that is still in iCloud is downloaded again by the "
                         "next full check."):
            media.forget_missing()
            self.win.client.send("accounts_changed")      # the worker tells the tray
            self.refresh(self.win.client.state())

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
            numbers = self._numbers[e["id"]]
            for k, v in enumerate([e.get("name") or e.get("apple_id", ""),
                                   human_time(numbers.last_backup) if numbers.last_backup else "Never",
                                   account_status(e, numbers)]):
                self.accounts_table.setItem(i, k, QTableWidgetItem(v))
        self.accounts_table.resizeColumnsToContents()

    def _open_folder(self) -> None:
        folder = self.win.ctx.settings.backup_folder
        if folder:
            open_path(folder)

    def refresh(self, state: dict) -> None:
        self.update_banner.refresh(state)
        self._numbers.current()
        self._show_accounts(state.get("accounts") or [])
        facts = self._facts(state)
        self._apply(home_view(facts), facts)
        self._show_free_space(facts.backup_folder)
        shown = (facts.account_id, sum(facts.numbers.by_type.values()))
        if self._recent_marker != shown:
            self._recent_marker = shown
            self._show_recent()

    def _facts(self, state: dict) -> HomeFacts:
        ctx = self.win.ctx
        s = ctx.settings
        account = ctx.accounts.get_by_identifier(s.apple_id.lower()) if s.apple_id else None
        return HomeFacts(state, self.win.client.is_alive(), ctx.account_id, s.apple_id,
                         s.backup_folder, s.auto_sync, s.sync_interval_minutes,
                         dict(account) if account else {}, self._numbers[ctx.account_id])

    def _apply(self, view: HomeView, facts: HomeFacts) -> None:
        self.dot.set(view.kind)
        self.ring.set_state({"busy": "busy", "good": "ok", "warn": "attention", "bad": "attention"}
                            .get(view.kind, "idle"), None)
        self.headline.setText(view.headline)
        self.detail.setText(view.detail)
        self.forget_button.setVisible(view.can_forget)
        self._action = view.action
        self.main_action.setText(view.action_text)
        self.main_action.setEnabled(view.action != "sync" or facts.alive)
        self.b_retry.setVisible(view.can_retry)
        self.b_retry.setEnabled(view.can_start)
        self.b_full.setEnabled(view.can_start)
        self.b_open.setEnabled(bool(facts.backup_folder))
        for name, texts in view.cards.items():
            self.told[name].set(*texts)

    def _show_free_space(self, folder: str) -> None:
        if not folder:
            return
        try:
            du = shutil.disk_usage(folder)
            self.c_free.set(human_bytes(du.free), f"of {human_bytes(du.total)}")
        except OSError:
            self.c_free.set("—", "drive not available")
