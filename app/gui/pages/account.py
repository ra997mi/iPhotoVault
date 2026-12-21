"""iCloud Account: sign in with Apple ID, password and two-factor code, and the chosen
account's own options (name, folder, region, Hidden album, automatic backups)."""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton)

from app.icloud.auth import AuthService, AuthState, AuthStatus
from app.gui.settings_widgets import Toggle
from app.gui.pages.storage import ChangeFolderDialog
from app.gui.widgets import (Card, Page, StatusDot, confirm, eye_icon, human_time, label,
                             primary)
from app.services.account_service import AccountService

log = logging.getLogger(__name__)

REGIONS = {"com": "Worldwide (icloud.com)", "cn": "Mainland China (icloud.com.cn)"}



class _Bridge(QObject):
    changed = Signal(str, object)   # session folder, AuthStatus; from the sign-in thread
    db_status = Signal(str, str)
    signed_out = Signal()


class AccountPage(Page):
    def __init__(self, win) -> None:
        super().__init__("Account",
                         "iPhotoVault signs in to iCloud the same way iCloud.com does, including "
                         "two-factor authentication. Your password is kept in Windows Credential "
                         "Manager, never in iPhotoVault's files.")
        self.win = win
        self.bridge = _Bridge()
        self.bridge.changed.connect(self._on_status)
        self.bridge.db_status.connect(self._on_db_status)
        self.bridge.signed_out.connect(self._forget_viewed)
        # One sign-in service per account (by session folder), so a sign-in in progress
        # survives switching to another account and back.
        self._auths: dict[str, AuthService] = {}
        # The context each service reads its settings from. Updated whenever the service is
        # used: after the first account is set up, the unscoped context gives way to the
        # account's own (same session folder), whose region and ADP live on its row.
        self._auth_ctx: dict = {}

        # status card
        status_card = Card()
        head = QHBoxLayout()
        self.dot = StatusDot()
        self.state_label = QLabel("Signed out")
        self.state_label.setObjectName("BannerTitle")
        head.addWidget(self.dot)
        head.addWidget(self.state_label)
        head.addStretch(1)
        status_card.body.addLayout(head)
        self.message = label("", sub=True)
        status_card.body.addWidget(self.message)
        self.content.addWidget(status_card)

        # sign-in form
        form_card = Card()
        form = QFormLayout()
        form.setSpacing(10)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Name shown in iPhotoVault, e.g. Sara")
        self.apple_id = QLineEdit()
        self.apple_id.setPlaceholderText("name@icloud.com")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Leave empty to use the saved password")
        self.show_password = self.password.addAction(eye_icon(False),
                                                     QLineEdit.ActionPosition.TrailingPosition)
        self.show_password.setToolTip("Show password")
        self.show_password.triggered.connect(self._toggle_password)
        self.remember = Toggle("Remember my password in Windows Credential Manager "
                                  "(lets backups continue after short session expiries)")
        self.adp = Toggle("My account uses Advanced Data Protection")
        self.region = QComboBox()
        for key, text in REGIONS.items():
            self.region.addItem(text, key)
        self.hidden = Toggle("Also back up the Hidden album (into a separate Hidden folder)")
        self.enabled = Toggle("Include in automatic backups")
        self.folder = label("", sub=True, selectable=True)
        self.b_folder = QPushButton("Change folder…")
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(self.b_folder)
        form.addRow("Name", self.name)
        form.addRow("Apple ID", self.apple_id)
        form.addRow("Password", self.password)
        form.addRow("", self.remember)
        form.addRow("", self.adp)
        form.addRow("iCloud region", self.region)
        form.addRow("", self.hidden)
        form.addRow("", self.enabled)
        form.addRow("Backup folder", folder_row)
        self.form = form
        form_card.body.addLayout(form)
        self.b_sign_in = primary(QPushButton("Sign in"))
        self.b_check = QPushButton("Check connection")
        self.b_cancel = QPushButton("Cancel")
        self.b_sign_out = QPushButton("Sign out")
        self.b_save = QPushButton("Save changes")
        self.b_remove = QPushButton("Remove account…")
        actions = QHBoxLayout()
        for b in (self.b_sign_in, self.b_check, self.b_cancel, self.b_sign_out, self.b_save):
            actions.addWidget(b)
        actions.addStretch(1)
        actions.addWidget(self.b_remove)
        form_card.body.addLayout(actions)
        self.content.addWidget(form_card)

        # verification code
        self.code_card = Card()
        self.code_card.body.addWidget(label("Two-factor authentication", wrap=False))
        self.code_hint = label("", sub=True)
        self.code_card.body.addWidget(self.code_hint)
        code_row = QHBoxLayout()
        self.code = QLineEdit()
        self.code.setPlaceholderText("6-digit code")
        self.code.setMaxLength(7)
        self.code.setFixedWidth(160)
        self.b_verify = primary(QPushButton("Verify"))
        code_row.addWidget(self.code)
        code_row.addWidget(self.b_verify)
        code_row.addStretch(1)
        self.code_card.body.addLayout(code_row)
        self.sms_row = QHBoxLayout()
        self.code_card.body.addLayout(self.sms_row)
        self.code_card.hide()
        self.content.addWidget(self.code_card)

        self.content.addWidget(label(
            "Good to know: Apple asks for a new verification code from time to time (often about "
            "every two months). iPhotoVault will notify you; backups pause until you sign in again. "
            "iPhotoVault never deletes anything from iCloud.", sub=True))
        self.content.addStretch(1)

        self.b_sign_in.clicked.connect(self._sign_in)
        self.b_verify.clicked.connect(self._verify)
        self.code.returnPressed.connect(self._verify)
        self.password.returnPressed.connect(self._sign_in)
        self.b_cancel.clicked.connect(lambda: self.auth.cancel())
        self.b_sign_out.clicked.connect(self._sign_out)
        self.b_check.clicked.connect(self._check)
        self.b_save.clicked.connect(self._save)
        self.b_folder.clicked.connect(self._change_folder)
        self.b_remove.clicked.connect(self._remove)
        self.enabled.clicked.connect(self._switch_automatic)
        self._load()

    # ------------------------------------------------------------- accounts
    @property
    def auth(self) -> AuthService:
        """The sign-in service of the account shown."""
        ctx = self.win.ctx
        key = str(ctx.session_dir)
        self._auth_ctx[key] = ctx
        auth = self._auths.get(key)
        if auth is None:
            auth = AuthService(session_dir=ctx.session_dir,
                               settings_provider=lambda: self._auth_ctx[key].settings,
                               password_store=ctx.apple_password_store,
                               on_change=lambda st: self.bridge.changed.emit(key, st),
                               on_db_status=self.bridge.db_status.emit)
            self._auths[key] = auth
        return auth

    def _scoped(self) -> bool:
        """False in "first account" mode: nothing set up yet, the global settings are edited."""
        return self.win.ctx.account_id is not None

    def _row(self):
        ctx = self.win.ctx
        if self._scoped():
            return ctx.accounts.get(ctx.account_id)
        apple_id = ctx.settings.apple_id
        return ctx.accounts.get_by_identifier(apple_id.lower()) if apple_id else None

    def _person(self) -> str:
        """The account's name for messages: its display name, else its Apple ID."""
        row = self._row()
        if row is None:
            return self.apple_id.text().strip()
        return row["display_name"] or row["account_identifier"]

    def account_changed(self) -> None:
        self._load()

    def refresh(self, state: dict) -> None:
        """The worker may find that the sign-in has expired while this page says "Signed in".
        Only the sign-in state is updated: edits in the form stay."""
        auth, row = self.auth, self._row()
        if auth.busy or row is None or auth.status.state != AuthState.SIGNED_IN:
            return
        stored = {"expired": AuthState.EXPIRED, "failed": AuthState.FAILED}.get(row["auth_status"])
        if stored is not None:
            auth._force(stored, "Sign in again to continue backing up.")

    def _switch_automatic(self, on: bool) -> None:
        """Works at once, like the switch it is (Home sends people here for it)."""
        ctx = self.win.ctx
        if not self._scoped():
            return
        ctx.accounts.update_profile(ctx.account_id, enabled=int(on))
        self.win.client.send("accounts_changed")
        if on and not ctx.settings.auto_sync:
            self.win.toast("Also turn on \u201cBack up automatically\u201d in Settings")
        else:
            self.win.toast(f"Automatic backups of this account are {'on' if on else 'off'}")

    def _stop_backup_of_this_account(self) -> None:
        """Free this account's iCloud session; another account's backup keeps running."""
        ctx = self.win.ctx
        try:
            state = self.win.client.state()
        except Exception:
            state = {}
        running = (state.get("progress") or {}).get("account_id")
        if not self._scoped() or (state.get("status") == "syncing"
                                  and running in (None, ctx.account_id)):
            self.win.client.send("stop")

    # ------------------------------------------------------------- state display
    def _load(self) -> None:
        s = self.win.ctx.settings
        scoped = self._scoped()
        account = self._row()
        self.apple_id.setText(s.apple_id)
        self.apple_id.setReadOnly(scoped)   # the Apple ID names the session and password
        self.name.setText((account["display_name"] or "") if scoped and account else "")
        self.remember.setChecked(s.store_apple_id_password)
        self.adp.setChecked(s.advanced_data_protection)
        self.region.setCurrentIndex(max(0, self.region.findData(s.icloud_domain)))
        self.hidden.setChecked(s.include_hidden_in_backups)
        self.enabled.setChecked(bool(account["enabled"]) if scoped and account else True)
        self.folder.setText(s.backup_folder or "No backup folder chosen yet")
        self.form.setRowVisible(self.name, scoped)
        self.form.setRowVisible(self.enabled, scoped)
        self.b_remove.setVisible(scoped)
        auth = self.auth
        if auth.busy:                       # a sign-in still running for this account
            self._on_status(str(self.win.ctx.session_dir), auth.status)
            return
        mapping = {"authenticated": AuthState.SIGNED_IN, "expired": AuthState.EXPIRED,
                   "failed": AuthState.FAILED}
        state = mapping.get(account["auth_status"], AuthState.SIGNED_OUT) if account else AuthState.SIGNED_OUT
        msg = (f"Last signed in {human_time(account['last_authenticated'])}."
               if account and account["last_authenticated"] else "")
        auth._force(state, msg)

    def _toggle_password(self) -> None:
        shown = self.password.echoMode() == QLineEdit.EchoMode.Password
        self.password.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        self.show_password.setIcon(eye_icon(shown))
        self.show_password.setToolTip("Hide password" if shown else "Show password")

    def _on_status(self, key: str, st: AuthStatus) -> None:
        if st.state == AuthState.SIGNED_IN:
            self.win.client.send("auth_changed")
        if key != str(self.win.ctx.session_dir):
            return                          # another account's sign-in, not shown now
        names = {AuthState.SIGNED_OUT: ("idle", "Signed out"),
                 AuthState.SIGNING_IN: ("busy", "Signing in…"),
                 AuthState.NEEDS_PASSWORD: ("warn", "Password needed"),
                 AuthState.NEEDS_CODE: ("warn", "Enter verification code"),
                 AuthState.NEEDS_SECURITY_KEY: ("warn", "Use your security key"),
                 AuthState.WAITING_APPROVAL: ("warn", "Approve on your iPhone"),
                 AuthState.SIGNED_IN: ("good", "Signed in"),
                 AuthState.EXPIRED: ("bad", "Sign-in expired"),
                 AuthState.FAILED: ("bad", "Sign-in failed")}
        kind, text = names[st.state]
        self.dot.set(kind)
        self.state_label.setText(text)
        self.message.setText(st.message)
        busy = st.state in (AuthState.SIGNING_IN, AuthState.NEEDS_CODE,
                            AuthState.NEEDS_SECURITY_KEY, AuthState.WAITING_APPROVAL)
        self.b_sign_in.setEnabled(not busy)
        self.b_check.setEnabled(not busy)
        self.b_cancel.setVisible(busy)
        signed_in = st.state == AuthState.SIGNED_IN
        self.b_sign_out.setVisible(signed_in)
        self.b_sign_out.setEnabled(True)
        # Signed in: no password to type and nothing to sign in to (Sign out, then sign in again).
        self.b_sign_in.setVisible(not signed_in)
        self.form.setRowVisible(self.password, not signed_in)
        self.apple_id.setEnabled(not busy)
        self.code_card.setVisible(st.state == AuthState.NEEDS_CODE)
        if st.state == AuthState.NEEDS_CODE:
            hint = st.message
            if not st.code_via_sms:
                person = self._person()
                devices = f"{person}'s Apple devices" if person else "your Apple devices"
                hint = f"The code was sent to {devices}. {hint}"
            self.code_hint.setText(hint)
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
            self.sms_row.addStretch(1)
        if st.state == AuthState.SIGNED_IN:
            self.password.clear()
        if st.state == AuthState.NEEDS_PASSWORD:
            self.password.setFocus()

    def _on_db_status(self, apple_id: str, value: str) -> None:
        accounts = self.win.ctx.accounts
        row = accounts.get_by_identifier(apple_id)
        account_id = row["id"] if row else accounts.upsert(apple_id)
        accounts.set_auth_status(account_id, value)

    # ------------------------------------------------------------- actions
    def _store_options(self) -> bool | None:
        """Save the form's options for the account shown. None (and a message) on errors,
        else whether the name or "Include in automatic backups" changed."""
        ctx = self.win.ctx
        before = ctx.accounts.get(ctx.account_id) if self._scoped() else None
        changes = dict(store_apple_id_password=self.remember.isChecked(),
                       advanced_data_protection=self.adp.isChecked(),
                       icloud_domain=self.region.currentData(),
                       include_hidden_in_backups=self.hidden.isChecked())
        if not self._scoped():
            changes["apple_id"] = self.apple_id.text().strip()
        try:
            ctx.settings_service.update(**changes)
            if self._scoped():
                ctx.accounts.update_profile(ctx.account_id,
                                            display_name=self.name.text().strip() or None,
                                            enabled=int(self.enabled.isChecked()))
        except Exception as exc:
            self.message.setText(str(exc))
            return None
        after = ctx.accounts.get(ctx.account_id) if before is not None else None
        return before is not None and (before["display_name"], before["enabled"]) != \
            (after["display_name"], after["enabled"])

    def _save(self) -> None:
        if self._store_options() is None:
            return
        self.win.client.send("accounts_changed")   # schedules, Hidden album, region
        self.win.toast("Account saved")
        self.win.accounts_changed()                # a new name shows in the switcher

    def _change_folder(self) -> None:
        if ChangeFolderDialog(self.win, self).exec():
            self._load()

    def _remove(self) -> None:
        ctx = self.win.ctx
        row = self._row()
        if not self._scoped() or row is None:
            return
        name = self._person()
        if self.auth.busy:
            self.message.setText("Finish or cancel the sign-in first.")
            return
        if not confirm(self, "Remove account",
                       f"Remove {name} from iPhotoVault?\n\nPhotoVault forgets this account's "
                       f"iCloud sign-in, saved password and backup records. The backup folder\n"
                       f"{row['backup_folder']}\nand every file in it stay where they are."):
            return
        base = self.win.base_ctx
        service = AccountService(base.accounts, base.apple_password_store, ctx=base)

        def auth_factory(scoped):
            return AuthService(session_dir=scoped.session_dir,
                               settings_provider=lambda: scoped.settings,
                               password_store=scoped.apple_password_store)
        try:
            service.remove_account(ctx.account_id, auth_factory=auth_factory)
        except RuntimeError:
            self.message.setText(f"A backup of {name} is running. Stop it on the Activity page, "
                                 "then remove the account.")
            return
        self._auths.pop(str(ctx.session_dir), None)
        self._auth_ctx.pop(str(ctx.session_dir), None)
        self.win.client.send("accounts_changed")
        self.win.toast(f"{name} was removed. The backup folder was kept.")
        self.win.accounts_changed()

    def _sign_in(self) -> None:
        apple_id = self.apple_id.text().strip()
        profile_changed = self._store_options()
        if profile_changed is None:
            return
        self._stop_backup_of_this_account()
        try:
            self.auth.sign_in(apple_id, self.password.text() or None, remember=self.remember.isChecked())
        except RuntimeError as exc:
            self.message.setText(str(exc))
        self.password.clear()
        if profile_changed:
            self.win.client.send("accounts_changed")   # automatic backups on/off
            self.win.accounts_changed()                # a new name shows in the switcher

    def _verify(self) -> None:
        try:
            self.auth.submit_code(self.code.text())
        except (ValueError, RuntimeError) as exc:
            self.code_hint.setText(str(exc))

    def _sign_out(self) -> None:
        if confirm(self, "Sign out", "Sign out of iCloud on this PC? Backups stop until you sign in "
                                     "again. Your backed-up files are not touched."):
            self._stop_backup_of_this_account()
            ctx, auth, bridge = self.win.ctx, self.auth, self.bridge
            apple_id, paths, account_id = ctx.settings.apple_id, ctx.paths, ctx.account_id

            class Job(QRunnable):       # waits until the backup has let go of the session
                def run(self) -> None:
                    from app.icloud.viewer import forget_viewer_session
                    try:
                        auth.sign_out(apple_id)
                        forget_viewer_session(paths, account_id)
                        bridge.signed_out.emit()
                    except Exception:
                        log.exception("Sign-out failed")
                        auth.report("Could not sign out: a backup may still be stopping. "
                                    "Try again in a minute.")

            self.b_sign_out.setEnabled(False)       # _on_status turns it on again
            self.message.setText("Signing out…")
            QThreadPool.globalInstance().start(Job())

    def _forget_viewed(self) -> None:
        if "icloud" in self.win.pages:
            self.win.pages["icloud"].account_changed()

    def _check(self) -> None:
        settings = self.win.ctx.settings          # snapshot on the GUI thread
        apple_id = settings.apple_id
        if not apple_id:
            return
        auth = self.auth

        class Job(QRunnable):
            def run(self) -> None:
                auth.check_session(apple_id, settings)

        self.dot.set("busy")
        self.message.setText("Checking the saved iCloud session…")
        # A check is a sign-in to Apple: no second one until it answers (_on_status
        # turns the buttons back on; check_session always reports).
        self.b_check.setEnabled(False)
        self.b_sign_in.setEnabled(False)
        QThreadPool.globalInstance().start(Job())
