"""The update banner (Home and About) and the What's new dialog.

The window only shows what the background worker publishes (update_available,
update_pending, update_progress, update_error) and sends it commands; the worker
downloads, proves and installs. See app/updates/agent.py.
"""

from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QMessageBox, QPushButton,
                               QTextBrowser, QVBoxLayout)

from app.gui.widgets import Card, label, primary
from app.updates.release import DOWNLOAD_PREFIX

RELEASES_PAGE = DOWNLOAD_PREFIX.removesuffix("download/")   # .../iPhotoVault/releases/

DISMISSED_KEY = "update_dismissed"     # window.ini: the version "Not now" was clicked for

STAGES = {"waiting": "waiting for the backup to finish",
          "downloading": "downloading ({pct}%)",
          "verifying": "checking the download",
          "installing": "installing - iPhotoVault will reopen"}


def backup_running(state: dict) -> bool:
    return state.get("status") == "syncing" or any(
        a.get("status") == "syncing" for a in state.get("accounts") or [])


def ask_backup_choice(parent) -> str | None:
    """A backup is running: "wait" (default), "stop" or None (cancel)."""
    box = QMessageBox(parent)
    box.setWindowTitle("Update iPhotoVault")
    box.setText("A backup is running.")
    wait = box.addButton("Update when the backup finishes", QMessageBox.ButtonRole.AcceptRole)
    stop = box.addButton("Stop the backup and update now", QMessageBox.ButtonRole.DestructiveRole)
    box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(wait)
    box.exec()
    clicked = box.clickedButton()
    return "wait" if clicked is wait else "stop" if clicked is stop else None


def _open_https(url: QUrl) -> None:
    if url.scheme() == "https":
        QDesktopServices.openUrl(url)


class WhatsNewDialog(QDialog):
    def __init__(self, version: str, notes: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"What's new in iPhotoVault {version}")
        self.resize(560, 480)
        lay = QVBoxLayout(self)
        self.text = QTextBrowser()
        # Release notes are not signed: only https links open (in the browser).
        self.text.setOpenLinks(False)
        self.text.anchorClicked.connect(_open_https)
        self.text.setMarkdown(notes or "No release notes.")
        lay.addWidget(self.text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)


class UpdateBanner(Card):
    def __init__(self, win, *, can_hide: bool = True) -> None:
        """can_hide: with a "Not now" button that hides this version (Home, not About)."""
        super().__init__()
        self.win = win
        self.can_hide = can_hide
        self._state: dict = {}
        row = QHBoxLayout()
        self.text = label("")
        row.addWidget(self.text, 1)
        self.whats_new = QPushButton("What's new")
        self.update_now = primary(QPushButton("Update now"))
        self.download = QPushButton("Download")
        self.try_again = primary(QPushButton("Try again"))
        self.cancel = QPushButton("Cancel update")
        self.not_now = QPushButton("Not now")
        self.buttons = [self.whats_new, self.update_now, self.download, self.try_again,
                        self.cancel, self.not_now]
        for b in self.buttons:
            row.addWidget(b)
        self.body.addLayout(row)
        self.whats_new.clicked.connect(self._whats_new)
        self.update_now.clicked.connect(self._update_now)
        self.try_again.clicked.connect(self._update_now)
        self.download.clicked.connect(self._download)
        self.cancel.clicked.connect(lambda: self.win.client.send("cancel_update"))
        self.not_now.clicked.connect(self._not_now)
        self.hide()

    # ------------------------------------------------------------ state
    @property
    def offer(self) -> dict | None:
        offer = self._state.get("update_available")
        return offer if isinstance(offer, dict) and offer.get("version") else None

    def _dismissed(self) -> str:
        if not self.can_hide:
            return ""
        return str(self.win.window_settings.value(DISMISSED_KEY, "") or "")

    def refresh(self, state: dict) -> None:
        self._state = state
        offer, pending = self.offer, state.get("update_pending")
        progress, error = state.get("update_progress"), state.get("update_error")
        show: set[QPushButton] = set()
        if pending and progress:
            stage = progress.get("stage", "waiting")
            total = progress.get("total") or 0
            pct = int(progress.get("done", 0) * 100 / total) if total else 0
            text = f"Updating to {pending.get('version', '')}: " + STAGES.get(stage, "").format(pct=pct)
            if stage in ("waiting", "downloading"):     # not once the download is done
                show.add(self.cancel)
        elif offer and self._dismissed() == offer["version"]:
            text = ""
        elif error and offer:
            text = f"The update was not installed: {error}"
            show |= {self.try_again, self.not_now}
        elif offer:
            text = f"iPhotoVault {offer['version']} is available."
            show |= {self.whats_new, self.not_now,
                     self.update_now if offer.get("installable") else self.download}
        else:
            text = ""
        if not self.can_hide:
            show.discard(self.not_now)
        self.text.setText(text)
        for b in self.buttons:
            b.setVisible(b in show)
        self.setVisible(bool(text))

    # ------------------------------------------------------------ actions
    def _whats_new(self) -> None:
        if self.offer:
            WhatsNewDialog(self.offer["version"], self.offer.get("notes", ""), self).exec()

    def _download(self) -> None:
        url = str((self.offer or {}).get("page_url") or "")
        QDesktopServices.openUrl(QUrl(url if url.startswith(RELEASES_PAGE) else RELEASES_PAGE))

    def _not_now(self) -> None:
        if self.offer:
            self.win.window_settings.setValue(DISMISSED_KEY, self.offer["version"])
            self.refresh(self._state)

    def _update_now(self) -> None:
        offer = self.offer
        if not offer:
            return
        stop = False
        if backup_running(self._state):
            choice = ask_backup_choice(self)
            if choice is None:
                return
            stop = choice == "stop"
        from app.workers.launcher import ensure_worker_running
        ensure_worker_running(self.win.client)
        if self.win.client.send("install_update", {"version": offer["version"],
                                                   "stop_backup": stop}) > 0:
            self.win.toast(f"Updating to {offer['version']}")
