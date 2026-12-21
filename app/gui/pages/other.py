"""Devices, Logs and About pages."""

from __future__ import annotations

import platform
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QTableWidget, QTableWidgetItem)

from app import __version__
from app.gui.icons import draw_icon
from app.gui.update_banner import UpdateBanner
from app.gui.widgets import Card, Page, human_time, label, open_path
from app.services.devices import scan_camera_models

# Next to the app package: the repo root, or _internal\ in the installed app.
NOTICES = Path(__file__).resolve().parents[3] / "THIRD_PARTY_NOTICES.txt"


class _ScanThread(QThread):
    done = Signal(object)

    def __init__(self, win) -> None:
        super().__init__()
        self.win = win

    def run(self) -> None:
        ctx = self.win.ctx.clone_for_thread()
        try:
            self.done.emit(scan_camera_models(ctx))
        finally:
            ctx.close()


class DevicesPage(Page):
    def __init__(self, win) -> None:
        super().__init__("Devices",
                         "Apple IDs on this PC and the cameras found in your library. iCloud Photos "
                         "keeps one library per Apple ID, so photos from several iPhones signed in "
                         "with the same Apple ID are all included in one backup.")
        self.win = win
        self.content.addWidget(label("Apple IDs", wrap=False))
        self.accounts = QTableWidget(0, 4)
        self.accounts.setHorizontalHeaderLabels(["Apple ID", "Status", "Last signed in", "Password"])
        self.accounts.verticalHeader().setVisible(False)
        self.accounts.horizontalHeader().setStretchLastSection(True)
        self.accounts.setMaximumHeight(160)
        self.content.addWidget(self.accounts)
        self.content.addWidget(label("Cameras found in your photos", wrap=False))
        self.devices = QTableWidget(0, 2)
        self.devices.setHorizontalHeaderLabels(["Camera / iPhone model", "Newest photo"])
        self.devices.verticalHeader().setVisible(False)
        self.devices.horizontalHeader().setStretchLastSection(True)
        self.devices.setMinimumHeight(220)
        self.content.addWidget(self.devices)
        row = QHBoxLayout()
        self.b_scan = QPushButton("Scan camera models")
        self.scan_note = label("Reads the camera model from up to 3,000 recent photos (read-only).", sub=True)
        row.addWidget(self.b_scan)
        row.addWidget(self.scan_note, 1)
        self.content.addLayout(row)
        self.content.addStretch(1)
        self.b_scan.clicked.connect(self._scan)
        self._thread = None

    def _scan(self) -> None:
        self.b_scan.setEnabled(False)
        self.scan_note.setText("Scanning…")
        self._thread = _ScanThread(self.win)
        self._thread.done.connect(lambda found: (self.b_scan.setEnabled(True),
                                                 self.scan_note.setText(f"Found {len(found)} camera model(s)."),
                                                 self.load()))
        self._thread.start()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def account_changed(self) -> None:
        if self.isVisible():
            self.load()

    def load(self) -> None:
        from app.services.account_service import AccountService
        ctx = self.win.ctx
        svc = AccountService(ctx.accounts, ctx.apple_password_store)
        rows = ctx.accounts.list()
        self.accounts.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vals = [r["account_identifier"], r["auth_status"].replace("_", " "),
                    human_time(r["last_authenticated"], relative=False),
                    "Saved in Credential Manager" if svc.has_password(r["account_identifier"]) else "Not saved"]
            for k, v in enumerate(vals):
                self.accounts.setItem(i, k, QTableWidgetItem(v))
        if ctx.account_id is None:
            devs = ctx.db.query_all("SELECT device_name, last_seen FROM devices ORDER BY last_seen DESC")
        else:
            devs = ctx.db.query_all("SELECT device_name, last_seen FROM devices WHERE account_id=? "
                                    "ORDER BY last_seen DESC", (ctx.account_id,))
        self.devices.setRowCount(len(devs))
        for i, d in enumerate(devs):
            self.devices.setItem(i, 0, QTableWidgetItem(d["device_name"]))
            self.devices.setItem(i, 1, QTableWidgetItem(human_time(d["last_seen"], relative=False)))
        self.devices.resizeColumnToContents(0)


class LogsPage(Page):
    LEVELS = ["All", "INFO", "WARNING", "ERROR"]

    def __init__(self, win) -> None:
        super().__init__("Logs", "Passwords, tokens and verification codes are removed before "
                                 "anything is written to these logs.", scroll=False)
        self.win = win
        bar = QHBoxLayout()
        self.which = QComboBox()
        self.which.addItems(["Background backup (worker.log)", "PhotoVault window (photovault.log)"])
        self.level = QComboBox()
        self.level.addItems(self.LEVELS)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter")
        b_reload = QPushButton("Refresh")
        b_open = QPushButton("Open logs folder")
        for w in (self.which, self.level, self.filter, b_reload, b_open):
            bar.addWidget(w)
        bar.addStretch(1)
        self.content.addLayout(bar)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        mono = QFont("Cascadia Mono")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)
        self.text.setFont(mono)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.content.addWidget(self.text, 1)
        for sig in (self.which.currentIndexChanged, self.level.currentIndexChanged):
            sig.connect(self.load)
        self.filter.returnPressed.connect(self.load)
        b_reload.clicked.connect(self.load)
        b_open.clicked.connect(lambda: open_path(str(self.win.ctx.paths.logs_dir)))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def load(self) -> None:
        name = "worker.log" if self.which.currentIndex() == 0 else "photovault.log"
        path = self.win.ctx.paths.logs_dir / name
        try:
            with open(path, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - 2_000_000))
                lines = fh.read().decode("utf-8", "replace").splitlines()[-3000:]
        except OSError:
            lines = ["(no log yet)"]
        lvl = self.level.currentText()
        if lvl != "All":
            keep = {"INFO": ("INFO", "WARNING", "ERROR"), "WARNING": ("WARNING", "ERROR"),
                    "ERROR": ("ERROR",)}[lvl]
            lines = [l for l in lines if any(f" {k}" in l[:40] for k in keep)]
        f = self.filter.text().strip().lower()
        if f:
            lines = [l for l in lines if f in l.lower()]
        self.text.setPlainText("\n".join(lines))
        self.text.moveCursor(QTextCursor.MoveOperation.End)


class AboutPage(Page):
    def __init__(self, win) -> None:
        super().__init__("About", "")
        self.win = win
        card = Card()
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(draw_icon(72))
        title = QLabel(f"iPhotoVault {__version__}")
        title.setObjectName("PageTitle")
        head.addWidget(logo)
        head.addWidget(title)
        head.addStretch(1)
        card.body.addLayout(head)
        card.body.addWidget(label("Private backup of iCloud Photos to this PC. No Mac, no iPhone app, "
                                  "no third-party cloud. Nothing is ever deleted from iCloud.", sub=True))
        self.engine = label("Download engine: checking…", sub=True)
        card.body.addWidget(self.engine)
        card.body.addWidget(label(f"Data folder: {win.ctx.paths.root}", sub=True, selectable=True))
        card.body.addWidget(label(f"Windows: {platform.platform()}", sub=True))
        self.diagnostics_button = QPushButton("Copy diagnostics")
        self.diagnostics_button.setToolTip("Copies the status to paste into a message when you ask "
                                           "for help. No passwords or codes; Apple IDs are masked.")
        self.diagnostics_button.clicked.connect(self._copy_diagnostics)
        diag_row = QHBoxLayout()
        diag_row.addWidget(self.diagnostics_button)
        diag_row.addWidget(label("For asking for help: no passwords or codes, Apple IDs masked.",
                                 sub=True))
        diag_row.addStretch(1)
        card.body.addLayout(diag_row)
        self.content.addWidget(card)
        upd = Card()
        self.update_line = label("Updates: not checked yet", sub=True)
        self.check_button = QPushButton("Check for updates")
        self.check_button.clicked.connect(self._check_updates)
        upd_row = QHBoxLayout()
        upd_row.addWidget(self.update_line, 1)
        upd_row.addWidget(self.check_button)
        upd.body.addLayout(upd_row)
        self.update_banner = UpdateBanner(win, can_hide=False)
        upd.body.addWidget(self.update_banner)
        self.content.addWidget(upd)
        lic = Card()
        lic.body.addWidget(label("Open-source components", wrap=False))
        lic.body.addWidget(label(
            "icloudpd (MIT) - the download engine that talks to iCloud\n"
            "Qt for Python / PySide6 (LGPL-3.0), FFmpeg (LGPL-2.1) for video playback\n"
            "Pillow (MIT-CMU), pi-heif (BSD-3) with libheif and libde265 (LGPL-3.0)\n"
            "keyring (MIT), requests (Apache-2.0) and other small libraries\n"
            "iPhotoVault itself is MIT-licensed.", sub=True))
        self.licenses_button = QPushButton("Open-source licenses")
        self.licenses_button.clicked.connect(lambda: open_path(str(NOTICES)))
        lic_row = QHBoxLayout()
        lic_row.addWidget(self.licenses_button)
        lic_row.addStretch(1)
        lic.body.addLayout(lic_row)
        self.content.addWidget(lic)
        lim = Card()
        lim.body.addWidget(label("Good to know", wrap=False))
        lim.body.addWidget(label(
            "• Apple offers no official iCloud Photos API for Windows. icloudpd uses the same web "
            "service as iCloud.com, so an Apple change can interrupt backups until icloudpd is updated.\n"
            "• Apple asks you to confirm your sign-in with a code from time to time. Backups pause until you do.\n"
            "• Photos still on your iPhone that haven't uploaded to iCloud yet can't be backed up until they do.\n"
            "• See docs\\LIMITATIONS.md for the full list.", sub=True))
        self.content.addWidget(lim)
        self.content.addStretch(1)
        threading.Thread(target=self._detect_engine, daemon=True).start()

    def _check_updates(self) -> None:
        from app.workers.launcher import ensure_worker_running
        ensure_worker_running(self.win.client)
        self.win.client.send("check_updates")
        self.update_line.setText("Updates: checking…")

    def refresh(self, state: dict) -> None:
        self.update_banner.refresh(state)
        error, when = state.get("update_check_error"), state.get("update_checked_at")
        if error:
            self.update_line.setText(f"Updates: could not check ({error})")
        elif when:
            self.update_line.setText(f"Updates: checked {human_time(when)}")
        elif self.update_line.text() != "Updates: checking…":
            self.update_line.setText("Updates: not checked yet")

    def _copy_diagnostics(self) -> None:
        from PySide6.QtWidgets import QApplication
        from app.services.diagnostics import diagnostics
        QApplication.clipboard().setText(diagnostics(self.win.base_ctx))
        self.win.toast("Diagnostics copied. Paste them into your message.")

    def _detect_engine(self) -> None:
        from app.icloud.locator import IcloudpdNotFound, locate
        try:
            info = locate()
            text = f"Download engine: icloudpd {info.version_text}" + ("" if info.supported else " (untested version)")
        except IcloudpdNotFound as exc:
            text = str(exc)
        self.engine_text = text

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if getattr(self, "engine_text", None):
            self.engine.setText(self.engine_text)
