"""Settings: every option, validated before saving."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QToolButton,
                               QVBoxLayout, QWidget)

from app.config import FILE_NAMING, FOLDER_STRUCTURES, LOG_LEVELS, SettingsError
from app.gui.settings_widgets import Choices, Toggle, days, minutes, seconds, speed
from app.gui.widgets import Card, Page, human_bytes, label, primary


def _left(button: QPushButton) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.addWidget(button)
    lay.addStretch(1)
    return lay


def _combo(options: dict[str, str]) -> QComboBox:
    c = QComboBox()
    for key, text in options.items():
        c.addItem(text, key)
    return c


def _section(layout: QVBoxLayout, title: str) -> QFormLayout:
    """A heading and a card with a form under it (Windows 11 Settings style)."""
    heading = QLabel(title)
    heading.setObjectName("SettingsHeading")
    layout.addWidget(heading)
    card = Card()
    form = QFormLayout()
    form.setHorizontalSpacing(20)
    form.setVerticalSpacing(10)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
    card.body.addLayout(form)
    layout.addWidget(card)
    return form


def _indented(widget: QWidget) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(28, 0, 0, 0)
    lay.addWidget(widget)
    lay.addStretch(1)
    return box


def _spin(lo: int, hi: int, suffix: str = "") -> QSpinBox:
    s = QSpinBox()
    s.setRange(lo, hi)
    if suffix:
        s.setSuffix(suffix)
    return s


class SettingsPage(Page):
    def __init__(self, win) -> None:
        super().__init__("Settings", "These settings apply to every account. Each account's own "
                                     "options (folder, region, Hidden album, password) are on the "
                                     "Account page.")
        self.win = win
        w: dict = {}
        self.w = w

        basic = self.content
        f = _section(basic, "Backup")
        w["auto_sync"] = Toggle("Back up automatically")
        w["sync_interval_minutes"] = minutes([5, 15, 30, 60, 120, 360, 720, 1440])
        w["folder_structure"] = _combo(FOLDER_STRUCTURES)
        w["download_live_photos"] = Toggle("Download the video part of Live Photos")
        w["download_edited_versions"] = Toggle("Also download edited versions (saved as -adjusted)")
        w["bandwidth_limit_kbps"] = speed([0, 256, 512, 1024, 2048, 5120, 10240, 25600])
        f.addRow(w["auto_sync"])
        f.addRow("Check for new photos every", w["sync_interval_minutes"])
        f.addRow("Folder layout", w["folder_structure"])
        f.addRow(w["download_live_photos"])
        f.addRow(w["download_edited_versions"])
        f.addRow("Download speed limit", w["bandwidth_limit_kbps"])
        f.addRow(label("Changing the folder layout (or the file names, under Advanced) after your "
                       "first backup makes icloudpd download everything again in the new layout.",
                       sub=True))

        f = _section(basic, "Windows")
        w["start_with_windows"] = Toggle("Start background backup when I sign in to Windows")
        w["minimize_to_tray"] = Toggle("Keep backing up from the system tray when this window closes")
        w["theme"] = _combo({"system": "Use Windows setting", "light": "Light", "dark": "Dark"})
        w["notifications_enabled"] = Toggle("Show Windows notifications")
        w["notify_backup_completed"] = Toggle("When a backup downloads new files")
        w["notify_new_media"] = Toggle("When new photos are found")
        w["notify_problems"] = Toggle("When something needs attention (sign-in, drive, storage, internet, no recent backup)")
        w["check_for_updates"] = Toggle("Check for updates automatically")
        for k in ("start_with_windows", "minimize_to_tray", "check_for_updates"):
            f.addRow(w[k])
        f.addRow("Theme", w["theme"])
        f.addRow(w["notifications_enabled"])
        for k in ("notify_backup_completed", "notify_new_media", "notify_problems"):
            f.addRow(_indented(w[k]))
        w["notifications_enabled"].toggled.connect(self._notifications_toggled)

        # everything else, folded away
        self.advanced_button = QToolButton()
        self.advanced_button.setObjectName("Disclosure")
        self.advanced_button.setCheckable(True)
        self.advanced_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.advanced_button.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced_button.setText("Advanced settings")
        self.advanced_button.toggled.connect(self._toggle_advanced)
        basic.addWidget(self.advanced_button)
        self.advanced = QWidget()
        adv = QVBoxLayout(self.advanced)
        adv.setContentsMargins(0, 0, 0, 0)
        adv.setSpacing(8)
        self.advanced.hide()
        basic.addWidget(self.advanced)

        f = _section(adv, "Files")
        w["file_naming"] = _combo(FILE_NAMING)
        w["separate_videos_folder"] = Toggle("Keep videos in a separate Videos folder")
        w["separate_live_photos_folder"] = Toggle("Keep Live Photo videos in a separate LivePhotos folder")
        w["write_xmp_sidecars"] = Toggle("Save metadata (captions, keywords, location) in .xmp files")
        w["sync_album_membership"] = Toggle("Record album membership during full scans")
        w["duplicate_detection"] = Toggle("Find identical files (duplicate report)")
        f.addRow("File names", w["file_naming"])
        for k in ("separate_videos_folder", "separate_live_photos_folder", "write_xmp_sidecars",
                  "sync_album_membership", "duplicate_detection"):
            f.addRow(w[k])

        f = _section(adv, "Checks")
        w["verify_library_days"] = days([(0, "Never"), (1, "Every day"), (7, "Every week"),
                                         (14, "Every 2 weeks"), (30, "Every month"),
                                         (90, "Every 3 months")])
        w["incremental_until_found"] = _spin(5, 10000, " items already backed up")
        f.addRow("Re-check every file on disk", w["verify_library_days"])
        f.addRow("A quick check stops after", w["incremental_until_found"])

        f = _section(adv, "Downloads")
        w["connection_timeout_s"] = seconds([10, 15, 30, 60, 120, 300, 600])
        w["download_timeout_s"] = seconds([300, 600, 1800, 3600, 7200, 21600, 86400])
        w["max_retries"] = _spin(0, 50, " times")
        w["retry_base_delay_s"] = seconds([30, 60, 300, 900, 3600])
        f.addRow("Give up connecting after", w["connection_timeout_s"])
        f.addRow("Stop a download with no progress after", w["download_timeout_s"])
        f.addRow("Try a failed file again", w["max_retries"])
        f.addRow("First new try after", w["retry_base_delay_s"])

        f = _section(adv, "Storage warnings")
        w["storage_warning_percent"] = _spin(1, 50, " % free")
        w["storage_warning_min_gb"] = _spin(0, 10000, " GB free")
        f.addRow("Warn when less than", w["storage_warning_percent"])
        f.addRow("…or less than", w["storage_warning_min_gb"])

        f = _section(adv, "Logs")
        w["log_level"] = _combo({k: k.capitalize() for k in sorted(LOG_LEVELS, key=["DEBUG", "INFO", "WARNING", "ERROR"].index)})
        f.addRow("Log detail", w["log_level"])

        buttons = QHBoxLayout()
        self.b_save = primary(QPushButton("Save"))
        self.b_revert = QPushButton("Revert")
        buttons.addWidget(self.b_save)
        buttons.addWidget(self.b_revert)
        buttons.addStretch(1)
        self.content.addLayout(buttons)
        self.b_save.clicked.connect(self.save)
        self.b_revert.clicked.connect(self.load)

        heading = QLabel("Maintenance")
        heading.setObjectName("SettingsHeading")
        self.content.addWidget(heading)
        g = Card()
        m = g.body
        m.addWidget(label("Clear cache deletes thumbnails and temporary files. They are rebuilt "
                          "when needed; your photos, records and sign-ins stay.", sub=True))
        self.b_clear = QPushButton("Clear cache")
        m.addLayout(_left(self.b_clear))
        m.addWidget(label("Reset forgets every account (backup records, iCloud sign-ins, saved "
                          "passwords) and restores default settings, like a new install. Your "
                          "backup folders, the files in them and iCloud are never touched.",
                          sub=True))
        self.b_reset = QPushButton("Reset iPhotoVault…")
        self.b_reset.setObjectName("Danger")
        m.addLayout(_left(self.b_reset))
        self.maint_msg = label("", sub=True)
        m.addWidget(self.maint_msg)
        self.content.addWidget(g)
        self.b_clear.clicked.connect(self._clear_cache)
        self.b_reset.clicked.connect(self._reset)
        self.content.addStretch(1)
        self.load()

    # ---------------------------------------------------------------- maintenance
    def _clear_cache(self) -> None:
        from app.services.maintenance import clear_cache
        freed = clear_cache(self.win.base_ctx.paths)
        self.win.thumbs.clear_memory()
        self.maint_msg.setText(f"Cache cleared ({human_bytes(freed)} freed).")

    def _ask_reset_word(self) -> str:
        text, ok = QInputDialog.getText(
            self, "Reset iPhotoVault",
            "This forgets every account, its backup records, iCloud sign-in and saved password,\n"
            "and restores default settings. Backup folders and iCloud are not touched.\n\n"
            "Type RESET to continue.", QLineEdit.EchoMode.Normal)
        return text if ok else ""

    def _reset(self) -> None:
        from app.icloud.auth import AuthService
        from app.services.maintenance import BackupRunning, reset_app
        if self._ask_reset_word().strip() != "RESET":
            self.maint_msg.setText("Reset cancelled.")
            return
        win = self.win

        def auth_factory(scoped):
            return AuthService(session_dir=scoped.session_dir,
                               settings_provider=lambda: scoped.settings,
                               password_store=scoped.apple_password_store)
        try:
            reset_app(win.base_ctx, auth_factory=auth_factory)
        except BackupRunning:
            self.maint_msg.setText("A backup is running. Pause it on the Home page, then reset.")
            return
        account_page = win.pages.get("account")
        for cache in ("_auths", "_auth_ctx"):
            getattr(account_page, cache, {}).clear()
        win.thumbs.clear_memory()
        win.client.send("accounts_changed")
        win.accounts_changed()
        win.apply_theme()
        self.load()
        self.maint_msg.setText("iPhotoVault was reset. Your backup folders were kept.")
        win.go("account")
        win.toast("iPhotoVault was reset. Set up an account to start again.")

    def _toggle_advanced(self, shown: bool) -> None:
        self.advanced.setVisible(shown)
        self.advanced_button.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)

    def _notifications_toggled(self, on: bool) -> None:
        for k in ("notify_backup_completed", "notify_new_media", "notify_problems"):
            self.w[k].setEnabled(on)

    def account_changed(self) -> None:
        pass   # these settings are shared by every account: keep any unsaved edits

    def load(self) -> None:
        s = self.win.ctx.settings
        for key, widget in self.w.items():
            value = getattr(s, key)
            if isinstance(widget, Choices):
                widget.setValue(int(value))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(bool(value))
            elif isinstance(widget, QSpinBox):
                widget.setValue(int(value))
            elif isinstance(widget, QComboBox):
                i = widget.findData(value)
                widget.setCurrentIndex(max(0, i))
        self._notifications_toggled(self.w["notifications_enabled"].isChecked())

    def values(self) -> dict:
        out = {}
        for key, widget in self.w.items():
            if isinstance(widget, Choices):
                out[key] = widget.value()
            elif isinstance(widget, QCheckBox):
                out[key] = widget.isChecked()
            elif isinstance(widget, QSpinBox):
                out[key] = widget.value()
            elif isinstance(widget, QComboBox):
                out[key] = widget.currentData()
        return out

    def save(self) -> bool:
        ctx = self.win.ctx
        old = ctx.settings
        new = replace(old, **self.values())
        has_files = self.win.base_ctx.media.total_bytes_stored() > 0   # the layout is shared
        if has_files and any(getattr(new, k) != getattr(old, k) for k in (
                "folder_structure", "file_naming", "separate_videos_folder",
                "separate_live_photos_folder")):
            ans = QMessageBox.warning(
                self, "Layout change", "Changing the folder layout or file names means icloudpd will "
                "download your whole library again in the new layout (your existing files stay where "
                "they are). Continue?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if ans != QMessageBox.StandardButton.Yes:
                return False
        try:
            ctx.settings_service.save(new)
        except SettingsError as exc:
            QMessageBox.warning(self, "Settings not saved", "\n".join(f"{k}: {v}" for k, v in exc.errors.items()))
            return False
        if new.start_with_windows != old.start_with_windows:
            from app.scheduler import windows_task
            ok, msg = windows_task.apply_setting(new.start_with_windows)
            if not ok and msg:
                QMessageBox.information(self, "Start with Windows", msg)
        if new.theme != old.theme:
            self.win.apply_theme()
        self.win.client.send("reload_settings")
        self.win.toast("Settings saved")
        return True
