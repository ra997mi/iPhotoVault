"""Desktop window entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from app.gui.icons import app_icon
from app.paths import AppPaths
from app.services.app_context import bootstrap


def run_gui(paths: AppPaths | None = None, *, start_worker: bool = True) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("PhotoVault")     # internal name: keeps the data folder and settings
    app.setOrganizationName("PhotoVault")
    from app import DISPLAY_NAME
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setWindowIcon(app_icon())
    from app.gui.single_instance import GuiLock, request_window
    paths = (paths or AppPaths.default()).ensure()
    lock = GuiLock(paths)
    if not lock.acquire():                 # a window is open: bring it forward instead
        ctx = bootstrap(paths, console_logging=False, log_file="photovault.log")
        try:
            request_window(ctx.db)
        finally:
            ctx.close()
        return 0
    from app.gui.modern import make_splash, should_show_splash
    splash = make_splash() if should_show_splash() else None
    if splash is not None:
        splash.show()
        app.processEvents()
    ctx = bootstrap(paths, console_logging=False, log_file="photovault.log")
    from app.gui.main_window import MainWindow
    window = MainWindow(ctx)
    window.show()
    if splash is not None:
        splash.finish(window)
    if start_worker:
        from app.workers.launcher import ensure_worker_running
        ensure_worker_running(window.client)
        # Again once a worker that was killed (e.g. by Setup) no longer looks alive.
        from PySide6.QtCore import QTimer
        QTimer.singleShot(25_000, window, lambda: ensure_worker_running(window.client))
    try:
        return app.exec()
    finally:
        ctx.close()
        lock.release()
