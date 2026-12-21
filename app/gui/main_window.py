"""Main window: sidebar navigation + pages, refreshed from the worker's status."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSettings, QSize, QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel,
                               QMainWindow, QPushButton, QStackedWidget, QStatusBar, QVBoxLayout,
                               QWidget)

from app import DISPLAY_NAME, __version__
from app.gui import theme
from app.gui.icons import app_icon
from app.gui.navigation import AccountCard, Section
from app.gui.single_instance import SHOW_WINDOW
from app.gui.pages.account import AccountPage
from app.gui.pages.activity import ActivityPage
from app.gui.pages.dashboard import DashboardPage
from app.gui.pages.icloud import ICloudPage
from app.gui.pages.media import AlbumsPage, MediaPage, PHOTO_FILTERS, VIDEO_FILTERS
from app.gui.pages.other import AboutPage, DevicesPage, LogsPage
from app.gui.pages.settings_page import SettingsPage
from app.gui.pages.storage import StoragePage
from app.gui.thumbnails import ThumbnailProvider
from app.gui.windows_look import animations_enabled, fade_in, install_title_bars, style_title_bar
from app.gui.widgets import StatusDot
from app.services.app_context import adopt_current_account
from app.updates.release import parse_version
from app.workers.ipc import WorkerClient

# Sidebar: (key, label, Segoe Fluent Icons glyph, tabs). An entry with tabs shows several
# pages under one title; each tab is (page key, tab label). Every page keeps its own key, so
# go("photos") opens My Backup on the Photos tab.
NAV = [("dashboard", "Home", "\uE80F", []),
       ("icloud", "iCloud", "\uE753", []),
       ("backup", "My Backup", "\uE91B", [("photos", "Photos"), ("videos", "Videos"),
                                           ("albums", "Albums")]),
       ("activity", "Activity", "\uE895", [("activity", "Backups"), ("logs", "Logs")]),
       ("account", "Account", "\uE77B", [("account", "Account"), ("devices", "Devices")]),
       ("settings", "Settings", "\uE713", [("settings", "General"), ("storage", "Storage"),
                                           ("about", "About")])]
BOTTOM = "settings"          # this entry sits at the bottom of the sidebar
PAGE_KEYS = [page for key, _, _, tabs in NAV for page in ([t[0] for t in tabs] or [key])]


def account_label(row) -> str:
    """How an account is named in lists: "<name> (<apple id>)", or the Apple ID alone."""
    name = (row["display_name"] or "").strip()
    return f"{name} ({row['account_identifier']})" if name else row["account_identifier"]



def _update_stage(state: dict) -> str | None:
    progress = state.get("update_progress")
    return progress.get("stage") if isinstance(progress, dict) else None


def _installing_newer(state: dict) -> bool:
    """The pending update is a newer version than this copy (not one that just finished)."""
    pending = state.get("update_pending")
    version = pending.get("version") if isinstance(pending, dict) else None
    want = parse_version("v" + version) if isinstance(version, str) else None
    have = parse_version("v" + __version__)
    return want is not None and have is not None and want > have

class GuiWorkerClient(WorkerClient):
    """Commands from buttons never raise into Qt: problems show in the status bar."""

    def __init__(self, db, window) -> None:
        super().__init__(db)
        self.window = window

    def send(self, command: str, payload: dict | None = None) -> int:
        try:
            cid = super().send(command, payload)
        except Exception as exc:
            self.window.toast(f"Could not send '{command}' to the background backup: {exc}")
            return -1
        if not self.is_alive() and command not in ("auth_changed", "reload_settings",
                                                       "accounts_changed", "shutdown"):
            self.window.toast("The background backup is not running - it will act on this when it starts.")
        return cid


class MainWindow(QMainWindow):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.base_ctx = ctx                  # unscoped: adding and removing accounts
        adopt_current_account(ctx)           # the one account set up before multi-account
        self.ctx = self._selected_ctx()      # scoped to the account shown
        self.setStatusBar(QStatusBar())
        self.client = GuiWorkerClient(ctx.db, self)
        self.setWindowTitle(DISPLAY_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1280, 820)
        self.setMinimumSize(960, 620)
        self.window_settings = QSettings(str(ctx.paths.root / "window.ini"), QSettings.Format.IniFormat)
        self._restore_place()                 # size and place of last time (the page is always Home)
        self.thumbs = ThumbnailProvider(ctx.paths.root / "Thumbnails", self)
        self.palette_ = theme.apply(QApplication.instance(), ctx.settings.theme)
        self.thumbs.dark = self.palette_.name == "dark"
        self.title_bars = install_title_bars(self)    # dark or light title bars, dialogs too

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(230)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(10, 16, 10, 12)
        side.setSpacing(2)
        top = QHBoxLayout()
        title = QLabel(DISPLAY_NAME)
        title.setObjectName("AppTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.worker_dot = StatusDot(size=10)
        top.addWidget(self.worker_dot)
        top.addSpacing(10)
        side.addLayout(top)
        self.account_card = AccountCard()
        self.account_card.chosen.connect(self.select_account)
        self.account_card.add_requested.connect(self._add_account)
        self.account_card.manage_requested.connect(lambda: self.go("account"))
        side.addWidget(self.account_card)
        side.addSpacing(10)
        self.stack = QStackedWidget()
        self.pages: dict = {}
        self.sections: dict[str, Section] = {}
        self.section_of: dict[str, str] = {}     # page key -> sidebar key
        self.buttons: dict[str, QPushButton] = {}
        group = QButtonGroup(self)
        icons = theme.has_icon_font()
        factories = {
            "dashboard": lambda: DashboardPage(self), "icloud": lambda: ICloudPage(self), "account": lambda: AccountPage(self),
            "photos": lambda: MediaPage(self, "Photos", "Every photo backed up to this PC.", PHOTO_FILTERS),
            "videos": lambda: MediaPage(self, "Videos", "Every video backed up to this PC.", VIDEO_FILTERS),
            "albums": lambda: AlbumsPage(self), "activity": lambda: ActivityPage(self),
            "storage": lambda: StoragePage(self), "devices": lambda: DevicesPage(self),
            "settings": lambda: SettingsPage(self), "logs": lambda: LogsPage(self),
            "about": lambda: AboutPage(self)}
        for key, text, glyph, tabs in NAV:
            if key == BOTTOM:
                side.addStretch(1)
                line = QFrame()
                line.setObjectName("NavLine")
                line.setFixedHeight(1)
                side.addWidget(line)
                side.addSpacing(4)
            if tabs:
                for page_key, _ in tabs:
                    self.pages[page_key] = factories[page_key]()
                    self.section_of[page_key] = key
                section = Section(text, [(k, label, self.pages[k]) for k, label in tabs])
                section.changed.connect(lambda _k: self.refresh())
                self.sections[key] = section
                self.stack.addWidget(section)
            else:
                self.pages[key] = factories[key]()
                self.section_of[key] = key
                self.stack.addWidget(self.pages[key])
            b = QPushButton(f"  {text}" if icons else text)
            b.setProperty("glyph", glyph)
            b.setIconSize(QSize(20, 20))
            b.setObjectName("Nav")
            b.setAccessibleName(text)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, k=key: self._open(k))
            group.addButton(b)
            self.buttons[key] = b
            side.addWidget(b)
        lay.addWidget(sidebar)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self._fill_account_card()
        self._paint_nav_icons()

        first_state = self.client.state()
        self._show_asked = first_state.get(SHOW_WINDOW)
        # "installing" left over from before this window opened (the update just finished,
        # or it failed) never closes the window: only a change to it seen while open does.
        self._update_stage = _update_stage(first_state)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.go("dashboard")                 # it shows what to set up when nothing is yet
        self.setup_wizard = None
        if not self.base_ctx.accounts.configured():
            QTimer.singleShot(0, lambda: self.start_setup(first_run=True))
        self.refresh()

    # ------------------------------------------------------------- accounts
    def _selected_ctx(self):
        """The context of the chosen account; the unscoped one while none is set up."""
        rows = self.base_ctx.accounts.configured()
        if not rows:
            return self.base_ctx
        ids = [r["id"] for r in rows]
        wanted = self.base_ctx.settings.selected_account_id
        return self.base_ctx.for_account(wanted if wanted in ids else ids[0])

    def _fill_account_card(self) -> None:
        self.account_card.set_accounts(self.base_ctx.accounts.configured(), self.ctx.account_id,
                                       account_label)
        self.account_card.setVisible(self.ctx.account_id is not None)   # set-up wizard first

    def _add_account(self) -> None:
        self.start_setup(first_run=False)

    def start_setup(self, *, first_run: bool) -> None:
        """The setup wizard: on first start, and for "Add account"."""
        from app.gui.setup_wizard import SetupWizard
        if self.setup_wizard is not None and self.setup_wizard.isVisible():
            self.setup_wizard.raise_()
            return
        self.setup_wizard = SetupWizard(self, first_run=first_run)
        self.setup_wizard.finished_setup.connect(self._setup_done)
        self.setup_wizard.open()

    def _setup_done(self, account_id: int, start: bool) -> None:
        self.select_account(account_id)
        if start:
            self.client.send("full_scan", {"account_id": account_id})
            self.go("dashboard")
        else:
            signed_in = (self.base_ctx.accounts.get(account_id) or {})["auth_status"] == "authenticated"
            self.go("dashboard" if signed_in else "account")

    def select_account(self, account_id: int) -> None:
        """Show `account_id` in every page (remembered for the next start)."""
        self.base_ctx.settings_service.update(selected_account_id=account_id)
        self.accounts_changed()

    def accounts_changed(self) -> None:
        """Accounts were switched, added, removed or renamed: rebuild ctx and reload pages."""
        self.ctx = self._selected_ctx()
        self._fill_account_card()
        for page in self.pages.values():
            if hasattr(page, "account_changed"):
                page.account_changed()
        self.refresh()

    def go(self, key: str) -> None:
        """Show page `key`; a page inside a section opens that section on its tab."""
        nav = self.section_of[key]
        section = self.sections.get(nav)
        if section is not None:
            section.show_tab(key)
        target = section if section is not None else self.pages[key]
        if target is not self.stack.currentWidget():
            self.stack.setCurrentWidget(target)
            if self.isVisible() and animations_enabled():
                fade_in(target)
        self.buttons[nav].setChecked(True)
        self.refresh()

    def _open(self, nav: str) -> None:
        """A sidebar click: a section opens on the tab it showed last."""
        section = self.sections.get(nav)
        self.go(section.current_key() if section is not None else nav)

    def current_page(self):
        widget = self.stack.currentWidget()
        return widget.current_page() if isinstance(widget, Section) else widget

    def back_up_now(self) -> None:
        """Back up the account shown: its first backup reads the whole library."""
        first = not self.ctx.sync.has_completed(["full_scan", "rescan", "retry_failed"])
        if self.request_backup("full_scan" if first else "sync_now") and self.client.is_alive():
            self.toast("Backup started")

    def request_backup(self, command: str) -> bool:
        """Ask the worker for a run of the account shown. Without a valid sign-in only the
        local library check can work: anything else leads to the Account page."""
        from app.services.account_service import needs_sign_in
        account_id = self.ctx.account_id
        if account_id is not None and command != "verify" \
                and needs_sign_in(self.ctx.accounts.get(account_id)):
            self.toast("Sign in to iCloud first")
            self.go("account")
            return False
        self.client.send(command, {"account_id": account_id} if account_id is not None else None)
        if not self.client.is_alive():
            self.toast("Background backup is not running. Start it on the Home page.")
        return True

    def _restore_place(self) -> None:
        s = self.window_settings
        rect = s.value("rect")
        if isinstance(rect, QRect) and rect.isValid() and any(
                sc.availableGeometry().intersects(rect) for sc in QGuiApplication.screens()):
            self.setGeometry(rect)            # skipped when that screen is no longer there
        if str(s.value("maximized", "false")).lower() == "true":
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)

    def _save_place(self) -> None:
        maximized = bool(self.windowState() & Qt.WindowState.WindowMaximized)
        self.window_settings.setValue("rect", self.normalGeometry() if maximized else self.geometry())
        self.window_settings.setValue("maximized", maximized)
        self.window_settings.sync()

    def come_forward(self) -> None:
        if self.windowState() & Qt.WindowState.WindowMinimized:
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def toast(self, text: str) -> None:
        self.statusBar().showMessage(text, 4000)

    def _paint_nav_icons(self) -> None:
        pal = self.palette_
        for b in self.buttons.values():
            b.setIcon(theme.glyph_icon(b.property("glyph"), pal.subtext, pal.accent))

    def apply_theme(self) -> None:
        self.palette_ = theme.apply(QApplication.instance(), self.ctx.settings.theme)
        self._paint_nav_icons()
        style_title_bar(self, self.palette_.name == "dark")
        self.pages["dashboard"].apply_look(self.palette_)
        self.thumbs.dark = self.palette_.name == "dark"

    def closeEvent(self, event) -> None:
        self._save_place()
        for t in self.findChildren(QTimer):
            t.stop()
        try:
            state = self.client.state()
            updating = state.get("update_pending") or state.get("update_progress")
            if not self.ctx.settings.minimize_to_tray and not updating:
                # user chose: no background backup after closing (an update still finishes)
                self.client.send("shutdown")
        except Exception:
            pass
        self.thumbs.pool.waitForDone(3000)
        super().closeEvent(event)

    def refresh(self) -> None:
        try:
            state = self.client.state()
        except Exception:
            self.timer.stop()   # database closed (application shutting down)
            return
        if self.ctx.account_id is None:
            s = self.base_ctx.settings
            if s.apple_id and s.backup_folder and adopt_current_account(self.base_ctx) is not None:
                self.accounts_changed()      # the first account is now set up
                return
        asked = state.get(SHOW_WINDOW)
        if asked and asked != self._show_asked:        # iPhotoVault was started again
            self._show_asked = asked
            self.come_forward()
        alive = self.client.is_alive()
        self.worker_dot.set("good" if alive else "idle")
        tip = ("Background backup is running" if alive
               else "Background backup is not running - backups happen only while it runs")
        self.worker_dot.setToolTip(tip)
        self.worker_dot.setAccessibleName(tip)
        stage = _update_stage(state)
        previous, self._update_stage = self._update_stage, stage
        if stage == "installing" and previous != "installing" and _installing_newer(state):
            self.close()                     # Setup replaces iPhotoVault and reopens it
            return
        page = self.current_page()
        if hasattr(page, "refresh"):
            page.refresh(state)
