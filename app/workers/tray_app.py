"""The background worker with a system-tray icon and Windows notifications.

The tray icon stays when the PhotoVault window is closed ("minimise to tray"):
Open PhotoVault, Back up now, Pause/Resume, Quit background backup.
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from app.gui.icons import app_icon
from app.notifications.notifier import Kind
from app.workers.ipc import WorkerClient
from app.workers.launcher import gui_argv, spawn
from app.workers.worker import AlreadyRunning, WorkerService

log = logging.getLogger(__name__)


class TrayNotifier(QObject):
    """Thread-safe bridge: the worker thread emits, the GUI thread shows the toast."""

    show = Signal(str, str, str)

    def notify(self, kind: Kind, title: str, message: str) -> None:
        self.show.emit(kind.value, title, message)


class WorkerThread(QThread):
    failed = Signal(str)

    def __init__(self, service: WorkerService) -> None:
        super().__init__()
        self.service = service

    def run(self) -> None:
        try:
            self.service.run_forever()
        except AlreadyRunning as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # pragma: no cover
            log.exception("Worker crashed")
            self.failed.emit(str(exc))



def tray_status(state: dict) -> str:
    """One line for the tray: who is being backed up, or who needs attention."""
    if state.get("update_progress"):
        return f"Updating to {(state.get('update_pending') or {}).get('version', '')}".strip()
    accounts = state.get("accounts") or []
    running = next((a for a in accounts if a.get("status") == "syncing"), None)
    need = [a.get("name") or a.get("apple_id", "") for a in accounts
            if a.get("status") in ("auth_required", "error", "waiting_destination")]
    if running:
        return f"Backing up {running.get('name') or running.get('apple_id', '')}"
    if need:
        return "Needs attention: " + ", ".join(need)
    late = next((f". {a['overdue']}" for a in accounts if a.get("overdue")), "")
    if state.get("paused"):
        return "Paused" + late
    if any(a.get("status") == "waiting_network" for a in accounts):
        return "Waiting for the internet" + late
    doubt = next((a for a in accounts if (a.get("health") or {}).get("kind", "good") != "good"), None)
    if doubt:
        name = f"{doubt.get('name') or doubt.get('apple_id', '')}: " if len(accounts) > 1 else ""
        return name + doubt["health"]["text"]
    if accounts and "next_run_at" in state and state["next_run_at"] is None:
        return "Automatic backups are off"
    if accounts:
        return "Up to date"
    return "Backing up iCloud Photos"


def tray_tooltip(state: dict) -> str:
    """The tray icon's hover text (Windows cuts it at 127 characters)."""
    from app import DISPLAY_NAME
    text = tray_status(state)
    return f"{DISPLAY_NAME} - {text[0].lower()}{text[1:]}"[:127]


def opens_window(reason) -> bool:
    """A click or double-click on the tray icon opens the window; right-click shows the menu."""
    R = QSystemTrayIcon.ActivationReason
    return reason in (R.Trigger, R.DoubleClick)


def run_tray(ctx) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("PhotoVault")
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.warning("No system tray available; running without an icon")

    notifier = TrayNotifier()
    service = WorkerService(ctx, notifier=notifier)
    client = WorkerClient(ctx.db)

    tray = QSystemTrayIcon(app_icon())
    tray.setToolTip(tray_tooltip({}))
    tip_timer = QTimer()
    tip_timer.setInterval(3000)
    menu = QMenu()
    status_action = QAction(tray_status({}))
    status_action.setEnabled(False)
    menu.addAction(status_action)
    menu.addSeparator()

    def show_status() -> None:
        state = client.state()
        tray.setToolTip(tray_tooltip(state))
        status_action.setText(tray_status(state))
        pause_action.setText("Resume backups" if state.get("paused") else "Pause backups")

    tip_timer.timeout.connect(show_status)
    tip_timer.start()
    open_action = QAction("Open iPhotoVault")
    sync_action = QAction("Back up now")
    pause_action = QAction("Pause backups")
    quit_action = QAction("Quit background backup")
    for a in (open_action, sync_action, pause_action):
        menu.addAction(a)
    menu.addSeparator()
    menu.addAction(quit_action)
    tray.setContextMenu(menu)

    open_action.triggered.connect(lambda: spawn(gui_argv()))
    sync_action.triggered.connect(lambda: client.send("sync_now"))

    def toggle_pause() -> None:
        paused = service.scheduler.paused
        client.send("resume" if paused else "pause")
        pause_action.setText("Pause backups" if paused else "Resume backups")

    pause_action.triggered.connect(toggle_pause)
    tray.activated.connect(lambda reason: spawn(gui_argv()) if opens_window(reason) else None)
    tray.messageClicked.connect(lambda: spawn(gui_argv()))   # e.g. "a new version is available"

    icons = {"auth_expired": QSystemTrayIcon.MessageIcon.Warning,
             "download_failed": QSystemTrayIcon.MessageIcon.Warning,
             "storage_low": QSystemTrayIcon.MessageIcon.Warning,
             "destination_unavailable": QSystemTrayIcon.MessageIcon.Warning,
             "offline": QSystemTrayIcon.MessageIcon.Warning,
             "backup_overdue": QSystemTrayIcon.MessageIcon.Warning}
    notifier.show.connect(lambda kind, title, msg: tray.showMessage(
        title, msg, icons.get(kind, QSystemTrayIcon.MessageIcon.Information), 8000))

    thread = WorkerThread(service)

    def quit_all() -> None:
        service.request_shutdown()
        thread.wait(60_000)
        tray.hide()
        app.quit()

    quit_action.triggered.connect(quit_all)
    thread.failed.connect(lambda msg: (log.info("%s", msg), app.quit()))
    thread.finished.connect(app.quit)
    app.aboutToQuit.connect(service.request_shutdown)   # Windows sign-out / shutdown
    tray.show()
    thread.start()
    code = app.exec()
    service.request_shutdown()
    thread.wait(60_000)
    return code
