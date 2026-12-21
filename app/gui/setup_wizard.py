"""Setup wizard: first start and "Add account", one decision per step.

Welcome (first start only) > Account (name, Apple ID) > Backup folder > Sign in (password,
verification code) > Ready (automatic backups, first backup). The account is created when the
folder step is accepted, so signing in can also wait: the Account page does it later.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)

from app import DISPLAY_NAME
from app.gui.settings_widgets import Toggle
from app.gui.widgets import eye_icon, human_bytes, label, primary
from app.icloud.auth import AuthService, AuthState
from app.services.account_service import AccountService, suggest_backup_folder

REGIONS = {"com": "Worldwide (icloud.com)", "cn": "Mainland China (icloud.com.cn)"}
STEPS = ("Welcome", "Account", "Backup folder", "Sign in", "Ready")


class _Bridge(QObject):
    changed = Signal(object)        # AuthStatus, from the sign-in thread
    db_status = Signal(str, str)


def _title(text: str) -> QLabel:
    t = QLabel(text)
    t.setProperty("wizardTitle", True)
    t.setWordWrap(True)
    return t


class SetupWizard(QDialog):
    finished_setup = Signal(int, bool)      # account id, start the first backup now

    def __init__(self, win, *, first_run: bool) -> None:
        super().__init__(win)
        self.win = win
        self.first_run = first_run
        self.account_id: int | None = None
        self.auth: AuthService | None = None
        self.signed_in = False
        self.setWindowTitle(f"Set up {DISPLAY_NAME}" if first_run else "Add account")
        self.setMinimumSize(640, 500)
        self.bridge = _Bridge()
        self.bridge.changed.connect(self._on_status)
        self.bridge.db_status.connect(self._on_db_status)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 22, 28, 22)
        lay.setSpacing(14)
        self.progress = QLabel()
        self.progress.setProperty("sub", True)
        lay.addWidget(self.progress)
        self.steps = QStackedWidget()
        lay.addWidget(self.steps, 1)
        self.error = label("")
        self.error.setProperty("error", True)
        lay.addWidget(self.error)
        nav = QHBoxLayout()
        self.back_button = QPushButton("Back")
        self.back_button.clicked.connect(self._back)
        self.next_button = primary(QPushButton("Next"))
        self.next_button.setDefault(True)
        self.next_button.clicked.connect(self._next)
        nav.addWidget(self.back_button)
        nav.addStretch(1)
        nav.addWidget(self.next_button)
        lay.addLayout(nav)

        self._build_welcome()
        self._build_account()
        self._build_folder()
        self._build_sign_in()
        self._build_ready()
        self._go(self.welcome if first_run else self.account_step)

    # ------------------------------------------------------------- pages
    def _page(self, title: str, text: str = "") -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        v.addWidget(_title(title))
        if text:
            v.addWidget(label(text, sub=True))
        self.steps.addWidget(page)
        return page, v

    def _build_welcome(self) -> None:
        self.welcome, v = self._page(f"Welcome to {DISPLAY_NAME}")
        v.addWidget(label(
            "Keep a safe copy of your iCloud Photos on this PC or on an external drive.\n\n"
            "•  Photos, videos, Live Photos and edits, checked file by file.\n"
            "•  Nothing is ever deleted from iCloud.\n"
            "•  Your password stays in Windows Credential Manager.\n\n"
            "Setting up takes about two minutes. You need your Apple ID, its password and "
            "your iPhone for the verification code."))
        v.addStretch(1)

    def _build_account(self) -> None:
        self.account_step, v = self._page("Whose iCloud Photos?",
                                          "The Apple ID you use on the iPhone.")
        form = QFormLayout()
        form.setSpacing(10)
        self.apple_id = QLineEdit()
        self.apple_id.setPlaceholderText("name@icloud.com")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Shown in iPhotoVault, e.g. Sara (optional)")
        self.region = QComboBox()
        for key, text in REGIONS.items():
            self.region.addItem(text, key)
        self.adp = Toggle("This account uses Advanced Data Protection")
        form.addRow("Apple ID", self.apple_id)
        form.addRow("Name", self.name)
        form.addRow("iCloud region", self.region)
        form.addRow("", self.adp)
        v.addLayout(form)
        v.addStretch(1)

    def _build_folder(self) -> None:
        self.folder_step, v = self._page("Where should the photos be kept?",
                                         "Any internal disk or external drive. Each account "
                                         "has its own folder.")
        row = QHBoxLayout()
        self.folder = QLineEdit()
        self.folder.textChanged.connect(self._update_free_space)
        browse = QPushButton("Change…")
        browse.clicked.connect(self._browse)
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        v.addLayout(row)
        self.free_space = label("", sub=True)
        v.addWidget(self.free_space)
        self.hidden = Toggle("Also back up the Hidden album (into its own Hidden folder)")
        self.hidden.setChecked(True)
        v.addWidget(self.hidden)
        v.addStretch(1)

    def _build_sign_in(self) -> None:
        self.sign_in_step, v = self._page("Sign in to iCloud",
                                          "The same sign-in as iCloud.com. Apple then sends a "
                                          "6-digit code to your iPhone.")
        self.sign_in_for = label("", sub=True)
        v.addWidget(self.sign_in_for)
        row = QHBoxLayout()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Apple ID password")
        self.show_password = self.password.addAction(eye_icon(False),
                                                     QLineEdit.ActionPosition.TrailingPosition)
        self.show_password.triggered.connect(self._toggle_password)
        self.password.returnPressed.connect(self._sign_in)
        self.sign_in_button = primary(QPushButton("Sign in"))
        self.sign_in_button.clicked.connect(self._sign_in)
        row.addWidget(self.password, 1)
        row.addWidget(self.sign_in_button)
        v.addLayout(row)
        self.remember = Toggle("Remember my password (kept in Windows Credential Manager)")
        self.remember.setToolTip("Backups can then sign in again by themselves when Apple asks.")
        self.remember.setChecked(True)
        v.addWidget(self.remember)
        self.code_row = QWidget()
        c = QHBoxLayout(self.code_row)
        c.setContentsMargins(0, 0, 0, 0)
        self.code = QLineEdit()
        self.code.setPlaceholderText("6-digit code")
        self.code.setMaxLength(7)
        self.code.setFixedWidth(160)
        self.code.returnPressed.connect(self._verify)
        self.verify_button = primary(QPushButton("Verify"))
        self.verify_button.clicked.connect(self._verify)
        c.addWidget(self.code)
        c.addWidget(self.verify_button)
        self.sms_row = QHBoxLayout()
        c.addLayout(self.sms_row)
        c.addStretch(1)
        self.code_row.hide()
        v.addWidget(self.code_row)
        self.sign_in_state = label("", sub=True)
        v.addWidget(self.sign_in_state)
        v.addStretch(1)
        later = QHBoxLayout()
        self.later_button = QPushButton("Sign in later")
        self.later_button.setFlat(True)
        self.later_button.clicked.connect(self._sign_in_later)
        later.addStretch(1)
        later.addWidget(self.later_button)
        v.addLayout(later)

    def _build_ready(self) -> None:
        self.ready_step, v = self._page("You're all set")
        self.ready_text = label("")
        v.addWidget(self.ready_text)
        self.automatic = Toggle("Back up automatically (checks for new photos regularly)")
        self.automatic.clicked.connect(self._save_automatic)
        v.addWidget(self.automatic)
        v.addStretch(1)
        buttons = QHBoxLayout()
        self.finish_button = QPushButton("Finish")
        self.finish_button.clicked.connect(lambda: self._finish(start=False))
        self.start_button = primary(QPushButton("Start first backup"))
        self.start_button.clicked.connect(lambda: self._finish(start=True))
        buttons.addStretch(1)
        buttons.addWidget(self.finish_button)
        buttons.addWidget(self.start_button)
        v.addLayout(buttons)

    # ------------------------------------------------------------- navigation
    def _order(self) -> list[QWidget]:
        pages = [self.account_step, self.folder_step, self.sign_in_step, self.ready_step]
        return ([self.welcome] if self.first_run else []) + pages

    def _go(self, page: QWidget) -> None:
        self.error.setText("")
        self.steps.setCurrentWidget(page)
        order = self._order()
        names = STEPS if self.first_run else STEPS[1:]
        i = order.index(page)
        self.progress.setText("   ›   ".join(f"<b>{n}</b>" if k == i else n
                                            for k, n in enumerate(names)))
        locked = page in (self.sign_in_step, self.ready_step) or self.account_id is not None
        self.back_button.setVisible(i > 0 and not locked)
        self.next_button.setVisible(page not in (self.sign_in_step, self.ready_step))
        self.next_button.setText("Get started" if page is self.welcome else "Next")
        self.next_button.setEnabled(page is not self.sign_in_step or self.signed_in)
        if page is self.folder_step and not self.folder.text():
            self.folder.setText(suggest_backup_folder(self.name.text().strip()))
        if page is self.sign_in_step:
            self.sign_in_for.setText(f"Apple ID: {self.apple_id.text().strip()}")
            self.password.setFocus()
        if page is self.ready_step:
            self._fill_ready()

    def _back(self) -> None:
        order = self._order()
        i = order.index(self.steps.currentWidget())
        if i > 0:
            self._go(order[i - 1])

    def _next(self) -> None:
        page = self.steps.currentWidget()
        if page is self.account_step and not self._check_account():
            return
        if page is self.folder_step and not self._create_account():
            return
        order = self._order()
        self._go(order[order.index(page) + 1])

    # ------------------------------------------------------------- steps
    def _check_account(self) -> bool:
        apple_id = self.apple_id.text().strip()
        if "@" not in apple_id or "." not in apple_id.split("@")[-1]:
            self.error.setText("Enter the Apple ID: the e-mail address you sign in to iCloud with.")
            return False
        row = self.win.base_ctx.accounts.get_by_identifier(apple_id.lower())
        if row is not None and row["backup_folder"]:
            self.error.setText(f"{apple_id} is already in {DISPLAY_NAME}. Pick it at the top of "
                               "the window instead.")
            return False
        return True

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Backup folder", self.folder.text())
        if d:
            self.folder.setText(str(Path(d)))

    def _update_free_space(self, text: str) -> None:
        p = Path(text.strip()) if text.strip() else None
        while p is not None and not p.exists() and p.parent != p:
            p = p.parent
        try:
            usage = shutil.disk_usage(p) if p is not None else None
        except OSError:
            usage = None
        self.free_space.setText(
            f"{human_bytes(usage.free)} free on {p.anchor or p}" if usage else
            "This drive is not available right now.")

    def _create_account(self) -> bool:
        if self.account_id is not None:
            return True
        base = self.win.base_ctx
        service = AccountService(base.accounts, base.apple_password_store, ctx=base)
        try:
            account_id = service.add_account(self.apple_id.text().strip(), self.name.text(),
                                             self.folder.text().strip())
        except ValueError as exc:
            self.error.setText(str(exc))
            return False
        base.accounts.update_profile(account_id, icloud_domain=self.region.currentData(),
                                     advanced_data_protection=int(self.adp.isChecked()),
                                     include_hidden=int(self.hidden.isChecked()))
        self.account_id = account_id
        self.win.client.send("accounts_changed")
        return True

    # ------------------------------------------------------------- sign in
    def _toggle_password(self) -> None:
        hidden = self.password.echoMode() == QLineEdit.EchoMode.Password
        self.password.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self.show_password.setIcon(eye_icon(hidden))

    def _scoped(self):
        return self.win.base_ctx.for_account(self.account_id)

    def _sign_in(self) -> None:
        if self.account_id is None:
            return
        scoped = self._scoped()
        scoped.accounts.update_profile(self.account_id, store_password=int(self.remember.isChecked()))
        settings = scoped.settings                       # snapshot on the GUI thread
        if self.auth is None:
            self.auth = AuthService(session_dir=scoped.session_dir,
                                    settings_provider=lambda: settings,
                                    password_store=scoped.apple_password_store,
                                    on_change=self.bridge.changed.emit,
                                    on_db_status=self.bridge.db_status.emit)
        try:
            self.auth.sign_in(self.apple_id.text().strip(), self.password.text() or None,
                              remember=self.remember.isChecked())
        except RuntimeError as exc:
            self.error.setText(str(exc))
        self.password.clear()

    def _verify(self) -> None:
        if self.auth is None:
            return
        try:
            self.auth.submit_code(self.code.text())
        except (ValueError, RuntimeError) as exc:
            self.error.setText(str(exc))

    def _on_db_status(self, apple_id: str, value: str) -> None:
        if self.account_id is not None:
            self.win.base_ctx.accounts.set_auth_status(self.account_id, value)

    def _on_status(self, st) -> None:
        busy = st.state in (AuthState.SIGNING_IN, AuthState.NEEDS_CODE,
                            AuthState.NEEDS_SECURITY_KEY, AuthState.WAITING_APPROVAL)
        self.sign_in_button.setEnabled(not busy)
        self.password.setEnabled(not busy)
        self.code_row.setVisible(st.state == AuthState.NEEDS_CODE)
        texts = {AuthState.SIGNING_IN: "Signing in…",
                 AuthState.NEEDS_CODE: "Enter the code Apple sent to your devices.",
                 AuthState.NEEDS_SECURITY_KEY: "Use your security key to continue.",
                 AuthState.WAITING_APPROVAL: "Approve the sign-in on your iPhone."}
        self.sign_in_state.setText(texts.get(st.state, st.message))
        if st.state == AuthState.NEEDS_CODE:
            self.code.clear()
            self.code.setFocus()
            while self.sms_row.count():
                w = self.sms_row.takeAt(0).widget()
                if w:
                    w.deleteLater()
            for key, number in st.sms_options:
                b = QPushButton(f"Text me at {number}")
                b.clicked.connect(lambda _=False, k=key: self.auth.request_sms(k))
                self.sms_row.addWidget(b)
        if st.state == AuthState.SIGNED_IN:
            self.signed_in = True
            self.win.client.send("auth_changed")
            self._go(self.ready_step)

    # ------------------------------------------------------------- finish
    def _fill_ready(self) -> None:
        who = self.name.text().strip() or self.apple_id.text().strip()
        folder = self.folder.text().strip()
        if self.signed_in:
            self.ready_text.setText(f"{who}'s photos will be kept in {folder}.\n\nThe first "
                                    "backup downloads the whole library. It can take hours for "
                                    "a large library; you can close the window meanwhile.")
        else:
            self.ready_text.setText(f"{who}'s photos will be kept in {folder}.\n\nSign in on the "
                                    "Account page when you are ready; the backup can "
                                    "start after that.")
        self.start_button.setEnabled(self.signed_in)
        self.start_button.setDefault(self.signed_in)

    def _sign_in_later(self) -> None:
        self._stop_sign_in()
        self._go(self.ready_step)

    def _stop_sign_in(self) -> None:
        """A sign-in left waiting for its code would keep the iCloud session locked."""
        if self.auth is not None and self.auth.busy:
            self.auth.cancel()

    def _save_automatic(self, on: bool) -> None:
        """At once, so closing the window with X keeps the choice too."""
        if self.account_id is not None:
            self.win.base_ctx.accounts.update_profile(self.account_id, enabled=int(on))
            self.win.client.send("accounts_changed")

    def _finish(self, *, start: bool) -> None:
        if self.account_id is None:
            self.reject()
            return
        self._stop_sign_in()
        self.win.base_ctx.accounts.update_profile(self.account_id,
                                                  enabled=int(self.automatic.isChecked()))
        self.win.client.send("accounts_changed")
        self.finished_setup.emit(self.account_id, start and self.signed_in)
        self.accept()

    def reject(self) -> None:
        self._stop_sign_in()
        if self.account_id is not None:      # the account exists: show it, sign in later
            self.finished_setup.emit(self.account_id, False)
        super().reject()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and \
                self.steps.currentWidget() is self.sign_in_step:
            return                               # Enter signs in / verifies, never "Next"
        super().keyPressEvent(event)
