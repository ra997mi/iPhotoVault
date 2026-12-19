"""The main window and tray: empty pages, shortcuts, size and place, one window, tray icon."""

from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence

from tests.test_gui import gctx, window  # noqa: F401


def photos(win, qtbot):
    win.show()
    win.go("photos")
    b = win.pages["photos"].browser
    qtbot.waitUntil(lambda: b.model.count() == 12, timeout=5000)
    return b


def test_section_tabs_keep_their_height(qtbot):
    """A page with wrapped text has a height-for-width, and Qt then takes its preferred
    height as its minimum. A tall page must not squash the section's title and tabs."""
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
    from app.gui import theme
    from app.gui.navigation import Section

    class Tall(QWidget):
        def sizeHint(self):
            return QSize(400, 2000)

    page = QWidget()
    lay = QVBoxLayout(page)
    wrapped = QLabel("Every photo backed up to this PC. " * 4)
    wrapped.setWordWrap(True)
    lay.addWidget(wrapped)
    lay.addWidget(Tall())
    section = Section("My Backup", [("a", "Photos", page), ("b", "Videos", QWidget())])
    section.setStyleSheet(theme.stylesheet(theme.resolve("light")))   # tabs: min-height 0
    qtbot.addWidget(section)
    section.resize(900, 500)
    section.show()
    qtbot.wait(20)
    tab = section.tab_buttons["a"]
    assert tab.height() >= tab.sizeHint().height()
    assert section.title.height() >= section.title.sizeHint().height()


# ------------------------------------------------------------------ empty states
def test_empty_filter_offers_to_clear_it(gctx, qtbot, window):
    b = photos(window(), qtbot)
    assert not b.empty.isVisible()
    b.search.setText("no-such-file")
    qtbot.waitUntil(lambda: b.model.count() == 0, timeout=3000)
    assert b.empty.isVisible() and "match" in b.empty_text.text()
    assert b.empty_button.text() == "Clear filters"
    b.empty_button.click()
    qtbot.waitUntil(lambda: b.model.count() == 12, timeout=3000)
    assert not b.empty.isVisible() and b.search.text() == ""


def test_empty_library_offers_a_backup(gctx, qtbot, window):
    gctx.db.execute("UPDATE media SET download_status='pending' WHERE media_type='video'")
    win = window()
    win.client.is_alive = lambda: True                   # no worker runs in tests
    win.show()
    win.go("videos")
    b = win.pages["videos"].browser
    qtbot.waitUntil(lambda: b.empty.isVisible(), timeout=3000)
    assert "No videos" in b.empty_text.text() and b.empty_button.text() == "Back up now"
    b.empty_button.click()
    row = gctx.db.query_one("SELECT command, payload FROM worker_commands ORDER BY id DESC LIMIT 1")
    assert row[0] in ("sync_now", "full_scan") and json.loads(row[1])["account_id"] == win.ctx.account_id
    assert "started" in win.statusBar().currentMessage().lower()


# ------------------------------------------------------------------ keyboard
def test_ctrl_f_and_space(gctx, qtbot, window, monkeypatch):
    from app.gui.pages import media
    b = photos(window(), qtbot)
    assert b.find_shortcut.key() == QKeySequence(QKeySequence.StandardKey.Find)
    opened = []
    monkeypatch.setattr(media, "open_path", lambda p: opened.append(p))
    b.view.setCurrentIndex(b.model.index_of(0))
    qtbot.keyClick(b.view, Qt.Key.Key_Space)
    assert len(opened) == 1 and opened[0].endswith(".JPG")
    qtbot.keyClick(b.view, Qt.Key.Key_Return)
    assert len(opened) == 2


# ------------------------------------------------------------------ window size
def test_window_size_is_remembered(gctx, qtbot):
    from app.gui.main_window import MainWindow
    win = MainWindow(gctx)
    win.show()
    win.resize(1010, 700)
    qtbot.wait(50)
    win.close()
    again = MainWindow(gctx)
    try:
        assert (again.width(), again.height()) == (1010, 700)
    finally:
        again.close()


def test_window_always_opens_on_home(gctx, qtbot):
    from app.gui.main_window import MainWindow
    win = MainWindow(gctx)
    win.go("settings")
    win.close()
    again = MainWindow(gctx)
    try:
        assert again.current_page() is again.pages["dashboard"]
    finally:
        again.close()


# ------------------------------------------------------------------ one window
def test_only_one_window(gctx, qtbot, window):
    from app.gui.single_instance import GuiLock, request_window
    first, second = GuiLock(gctx.paths), GuiLock(gctx.paths)
    assert first.acquire()
    try:
        assert not second.acquire()                     # a window is open already
        win = window()
        win.show()
        win.showMinimized()
        request_window(gctx.db)                         # what the second start does
        win.refresh()
        assert not (win.windowState() & Qt.WindowState.WindowMinimized)
    finally:
        first.release()
    assert second.acquire()                             # free again once the window closed
    second.release()


def test_tray_single_click_opens_and_menu_shows_status():
    from PySide6.QtWidgets import QSystemTrayIcon
    from app.workers.tray_app import opens_window, tray_status
    R = QSystemTrayIcon.ActivationReason
    assert opens_window(R.Trigger) and opens_window(R.DoubleClick)
    assert not opens_window(R.Context)
    assert tray_status({"accounts": [{"name": "Sara", "status": "syncing"}]}) == "Backing up Sara"
    assert tray_status({"paused": True, "accounts": [{"status": "idle"}]}) == "Paused"


def test_second_start_hands_over_and_exits(tmp_path, qtbot):
    from app.gui.app import run_gui
    from app.gui.single_instance import SHOW_WINDOW, GuiLock
    from app.paths import AppPaths
    from app.services.app_context import bootstrap
    from app.workers.ipc import WorkerClient
    paths = AppPaths(tmp_path / "pv").ensure()
    held = GuiLock(paths)
    assert held.acquire()                               # "the first window"
    try:
        assert run_gui(paths, start_worker=False) == 0  # returns at once, no second window
    finally:
        held.release()
    ctx = bootstrap(paths, console_logging=False)
    try:
        assert WorkerClient(ctx.db).state().get(SHOW_WINDOW)
    finally:
        ctx.close()


def test_tray_tooltip_names_the_account():
    from app.workers.tray_app import tray_tooltip
    busy = {"status": "syncing", "accounts": [{"id": 1, "name": "Sara", "status": "syncing"},
                                              {"id": 2, "name": "Dad", "status": "idle"}]}
    assert "Sara" in tray_tooltip(busy)
    idle = {"status": "idle", "accounts": [{"id": 2, "name": "Dad", "status": "idle"}]}
    assert "up to date" in tray_tooltip(idle).lower()
    need = {"status": "idle", "accounts": [{"id": 2, "name": "Dad", "status": "auth_required"}]}
    assert "Dad" in tray_tooltip(need)
    assert len(tray_tooltip(busy)) < 128          # Windows cuts tray tooltips at 127 characters


def test_window_always_opens_on_the_dashboard(gctx, window):
    from dataclasses import replace
    svc = gctx.settings_service.base if hasattr(gctx.settings_service, "base") else gctx.settings_service
    svc.save(replace(svc.load(), backup_folder=""))
    gctx.accounts.db.execute("UPDATE accounts SET backup_folder=NULL")   # no folder chosen yet
    win = window()
    assert win.current_page() is win.pages["dashboard"]
