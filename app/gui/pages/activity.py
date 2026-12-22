"""Activity: backup runs, their events, and manual controls."""

from __future__ import annotations

from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from app.gui.widgets import Page, confirm, human_bytes, human_time, label
from app.services.health import plural
from app.services.not_saved import not_saved

LIST_LIMIT = 500

JOB_NAMES = {"incremental": "Quick check", "full_scan": "Full scan", "retry_failed": "Retry failed",
             "rescan": "Full rescan + verify", "verify": "Verify library", "albums": "Albums",
             "auth": "Sign-in"}


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    t.setAlternatingRowColors(True)
    t.horizontalHeader().setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Stretch)
    return t


class ActivityPage(Page):
    def __init__(self, win) -> None:
        super().__init__("Activity", "Every backup run and what happened.")
        self.win = win
        self._was_syncing = False
        c = win.client
        actions = QHBoxLayout()
        buttons = [("Sync now", "sync_now"), ("Full rescan", "rescan"), ("Retry failed", "retry_failed"),
                   ("Verify library", "verify"), ("Refresh albums", "albums"), ("Stop", "stop"),
                   ("Restart", "restart")]
        for text, cmd in buttons:
            b = QPushButton(text)
            if cmd == "rescan":
                b.clicked.connect(lambda _=False: confirm(
                    self, "Full rescan", "Walk the whole iCloud library and re-check every file on "
                                         "disk? This can take a long time for large libraries.")
                    and win.request_backup("rescan"))
            elif cmd in ("stop", "restart"):         # whatever is running now
                b.clicked.connect(lambda _=False, cmd=cmd: c.send(cmd))
            else:
                b.clicked.connect(lambda _=False, cmd=cmd: win.request_backup(cmd))
            actions.addWidget(b)
        actions.addStretch(1)
        self.content.addLayout(actions)

        self.not_saved_box = QWidget()       # only when something is missing
        box = QVBoxLayout(self.not_saved_box)
        box.setContentsMargins(0, 0, 0, 0)
        self.not_saved_title = label("", wrap=False)
        box.addWidget(self.not_saved_title)
        self.not_saved = _table(["File", "Why"])
        self.not_saved.setMinimumHeight(140)
        box.addWidget(self.not_saved)
        self.not_saved_box.hide()
        self.content.addWidget(self.not_saved_box)

        self.content.addWidget(label("Runs", wrap=False))
        self.runs = _table(["Type", "Status", "Started", "Finished", "Downloaded", "Failed", "Data", "Note"])
        self.runs.setMinimumHeight(260)
        self.content.addWidget(self.runs)
        self.content.addWidget(label("Events", wrap=False))
        self.events = _table(["Time", "Level", "Message"])
        self.events.setMinimumHeight(300)
        self.content.addWidget(self.events)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def account_changed(self) -> None:
        if self.isVisible():
            self.load()

    def refresh(self, state: dict) -> None:
        syncing = state.get("status") == "syncing"
        if syncing or self._was_syncing:             # once more when it has ended
            self._load_runs()
        if self._was_syncing and not syncing:
            self._load_not_saved()
        self._was_syncing = syncing

    def _load_not_saved(self) -> None:
        items = not_saved(self.win.ctx.media, self.win.ctx.sync)
        self.not_saved_box.setVisible(bool(items))
        more = f" (the first {LIST_LIMIT:,} are shown)" if len(items) > LIST_LIMIT else ""
        self.not_saved_title.setText(f"Not saved: {plural(len(items), 'file')}{more}")
        items = items[:LIST_LIMIT]
        self.not_saved.setRowCount(len(items))
        for i, item in enumerate(items):
            self.not_saved.setItem(i, 0, QTableWidgetItem(item.name))
            self.not_saved.setItem(i, 1, QTableWidgetItem(item.why))
        self.not_saved.resizeColumnToContents(0)

    def load(self) -> None:
        self._load_not_saved()
        self._load_runs()

    def _load_runs(self) -> None:
        jobs = self.win.ctx.sync.jobs_with_numbers(200)
        self.runs.setRowCount(len(jobs))
        for i, j in enumerate(jobs):
            vals = [JOB_NAMES.get(j["job_type"], j["job_type"]), j["status"].capitalize(),
                    human_time(j["started_at"], relative=False), human_time(j["completed_at"], relative=False),
                    str(j["files_downloaded"] or 0), str(j["files_failed"] or 0),
                    human_bytes(j["bytes_downloaded"] or 0), j["error_message"] or ""]
            for k, v in enumerate(vals):
                self.runs.setItem(i, k, QTableWidgetItem(v))
        self.runs.resizeColumnsToContents()
        events = self.win.ctx.sync.events(500)
        self.events.setRowCount(len(events))
        for i, e in enumerate(events):
            for k, v in enumerate([human_time(e["created_at"], relative=False), e["level"].capitalize(),
                                   e["message"]]):
                self.events.setItem(i, k, QTableWidgetItem(v))
        self.events.resizeColumnToContents(0)
