"""iCloud sign-in through icloudpd --auth-only.

PhotoVault never talks to Apple's sign-in servers itself. icloudpd does, using
Apple's normal web sign-in including two-factor authentication. PhotoVault:
- puts the password in Credential Manager where icloudpd reads it;
- relays the verification code (or SMS choice) the user types to icloudpd;
- tracks the result in a small state machine and in the accounts table.

A non-interactive session check (used by the background worker) stops icloudpd
as soon as it reports that two-factor authentication is needed, so a scheduled
check does not keep sending prompts to the user's iPhone.
"""

from __future__ import annotations

import enum
import logging
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.downloader.process import IcloudpdProcess
from app.icloud.commands import auth_args
from app.icloud.locator import IcloudpdInfo, IcloudpdNotFound, locate
from app.icloud.output_parser import Ev, Event, Prompt
from app.security.credentials import CredentialStore, apple_id_secret_name, normalize_apple_id
from app.workers.locks import FileLock

log = logging.getLogger(__name__)


class AuthState(str, enum.Enum):
    SIGNED_OUT = "signed_out"
    SIGNING_IN = "signing_in"
    NEEDS_PASSWORD = "needs_password"
    NEEDS_CODE = "needs_code"
    NEEDS_SECURITY_KEY = "needs_security_key"
    WAITING_APPROVAL = "waiting_approval"     # ADP web-access approval on an Apple device
    SIGNED_IN = "signed_in"
    EXPIRED = "expired"
    FAILED = "failed"


TRANSITIONS: dict[AuthState, set[AuthState]] = {
    AuthState.SIGNED_OUT: {AuthState.SIGNING_IN},
    AuthState.SIGNING_IN: {AuthState.NEEDS_PASSWORD, AuthState.NEEDS_CODE,
                           AuthState.NEEDS_SECURITY_KEY, AuthState.WAITING_APPROVAL,
                           AuthState.SIGNED_IN, AuthState.EXPIRED, AuthState.FAILED,
                           AuthState.SIGNED_OUT},
    AuthState.NEEDS_CODE: {AuthState.SIGNING_IN, AuthState.NEEDS_CODE, AuthState.SIGNED_IN,
                           AuthState.FAILED, AuthState.SIGNED_OUT, AuthState.WAITING_APPROVAL},
    AuthState.NEEDS_SECURITY_KEY: {AuthState.SIGNED_IN, AuthState.FAILED, AuthState.SIGNED_OUT},
    AuthState.WAITING_APPROVAL: {AuthState.SIGNED_IN, AuthState.FAILED, AuthState.SIGNED_OUT},
    AuthState.NEEDS_PASSWORD: {AuthState.SIGNING_IN, AuthState.SIGNED_OUT},
    AuthState.SIGNED_IN: {AuthState.SIGNING_IN, AuthState.EXPIRED, AuthState.SIGNED_OUT},
    AuthState.EXPIRED: {AuthState.SIGNING_IN, AuthState.SIGNED_OUT},
    AuthState.FAILED: {AuthState.SIGNING_IN, AuthState.SIGNED_OUT},
}

# Mapping to the accounts.auth_status column.
DB_STATUS = {
    AuthState.SIGNED_OUT: "signed_out", AuthState.SIGNING_IN: "authenticating",
    AuthState.NEEDS_PASSWORD: "expired", AuthState.NEEDS_CODE: "needs_mfa",
    AuthState.NEEDS_SECURITY_KEY: "needs_mfa", AuthState.WAITING_APPROVAL: "needs_mfa",
    AuthState.SIGNED_IN: "authenticated", AuthState.EXPIRED: "expired",
    AuthState.FAILED: "failed",
}


class InvalidTransition(RuntimeError):
    pass


@dataclass
class AuthStatus:
    state: AuthState = AuthState.SIGNED_OUT
    message: str = ""
    sms_options: list[tuple[str, str]] = field(default_factory=list)  # (letter, masked number)
    code_via_sms: bool = False


FRIENDLY = {
    Ev.AUTH_FAILED: "Apple did not accept the Apple ID or password. Check them and try again.",
    Ev.AUTH_NO_SESSION: "Your iCloud sign-in has expired. Enter your password to sign in again.",
    Ev.MFA_FAILED: "The verification code was not accepted. Start sign-in again to get a new code.",
    Ev.ADP_WEB_ACCESS_DISABLED: ("iCloud web access is turned off for this account (Advanced Data "
                                 "Protection). On your iPhone open Settings > your name > iCloud and "
                                 "turn on 'Access iCloud Data on the Web', then try again."),
    Ev.CONNECTION_ERROR: "iPhotoVault could not reach iCloud. Check your internet connection.",
    Ev.SERVICE_UNAVAILABLE: "iCloud Photos is not available right now. Try again later.",
    Ev.APPLE_REFUSING: ("Apple is refusing sign-ins from iPhotoVault for now, usually after many "
                        "sign-in attempts in a short time. Your password was not checked. Wait a "
                        "few hours, then sign in once."),
    Ev.KEYRING_ERROR: "Windows Credential Manager could not be read.",
}


class AuthService:
    """Owns one sign-in attempt at a time. Callbacks run on a background thread."""

    def __init__(self, *, session_dir: Path, settings_provider: Callable[[], object],
                 password_store: CredentialStore | None,
                 on_change: Callable[[AuthStatus], None] | None = None,
                 on_db_status: Callable[[str, str], None] | None = None,
                 engine: IcloudpdInfo | None = None) -> None:
        self.session_dir = session_dir
        self.settings_provider = settings_provider
        self.password_store = password_store
        self.on_change = on_change or (lambda s: None)
        self.on_db_status = on_db_status or (lambda apple_id, status: None)
        self._engine = engine
        self.status = AuthStatus()
        self._proc: IcloudpdProcess | None = None
        self._thread: threading.Thread | None = None
        self._apple_id = ""
        self._lock = threading.RLock()
        self._settings = None
        self.session_lock = FileLock(session_dir / ".session.lock")
        self._check_running = threading.Lock()
        self._cancelled = threading.Event()      # also before icloudpd has started

    # ------------------------------------------------------------- state
    def _set(self, state: AuthState, message: str = "", **extra) -> None:
        with self._lock:
            if state != self.status.state and state not in TRANSITIONS[self.status.state]:
                raise InvalidTransition(f"{self.status.state.value} -> {state.value}")
            self.status = AuthStatus(state, message,
                                     extra.get("sms_options", self.status.sms_options),
                                     extra.get("code_via_sms", False))
            snapshot = AuthStatus(**vars(self.status))
        if self._apple_id:
            self.on_db_status(self._apple_id, DB_STATUS[state])
        self.on_change(snapshot)

    def _force(self, state: AuthState, message: str = "", **extra) -> None:
        """Set a state regardless of transitions (used when restoring stored status)."""
        with self._lock:
            self.status = AuthStatus(state, message, extra.get("sms_options", []),
                                     extra.get("code_via_sms", False))
            snapshot = AuthStatus(**vars(self.status))
        self.on_change(snapshot)

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def engine(self) -> IcloudpdInfo:
        if self._engine is None:
            self._engine = locate()
        return self._engine

    # ------------------------------------------------------------- interactive sign-in
    def sign_in(self, apple_id: str, password: str | None = None, *, remember: bool = True) -> None:
        if self.busy:
            raise RuntimeError("A sign-in is already in progress")
        self._apple_id = normalize_apple_id(apple_id)
        if self.status.state not in TRANSITIONS or AuthState.SIGNING_IN not in TRANSITIONS[self.status.state]:
            self._force(AuthState.SIGNED_OUT)
        self._cancelled.clear()
        self._set(AuthState.SIGNING_IN, "Contacting Apple...")
        # Settings are read here, on the caller's thread (database connections are per thread).
        self._settings = self.settings_provider()
        self._thread = threading.Thread(target=self._run_sign_in, args=(password, remember),
                                        name="auth", daemon=True)
        self._thread.start()

    def submit_code(self, code: str) -> None:
        code = code.strip().replace(" ", "")
        if not (len(code) == 6 and code.isdigit()):
            raise ValueError("The verification code has 6 digits")
        self._require_prompt()
        self._set(AuthState.SIGNING_IN, "Checking the code...")   # before: see request_sms
        self._answer(code)

    def request_sms(self, letter: str) -> None:
        if letter not in {k for k, _ in self.status.sms_options}:
            raise ValueError("Unknown phone number option")
        self._require_prompt()
        # Status first: icloudpd may ask for the code before _answer returns, and that
        # prompt must not be overwritten by this older message.
        self._set(AuthState.SIGNING_IN, "Sending a text message...")
        self._answer(letter)

    def cancel(self) -> None:
        self._cancelled.set()
        if self._proc:
            self._proc.stop()

    def wait(self, timeout: float | None = None) -> AuthStatus:
        if self._thread:
            self._thread.join(timeout)
        return self.status

    def _require_prompt(self) -> None:
        if not self._proc or not self._proc.running:
            raise RuntimeError("Sign-in is not waiting for input")

    def _answer(self, text: str) -> None:
        self._require_prompt()
        self._proc.send_line(text)

    def _run_sign_in(self, password: str | None, remember: bool) -> None:
        stored_now = False
        previous: str | None = None
        secret = apple_id_secret_name(self._apple_id)
        try:
            deadline = time.monotonic() + 120
            while not self.session_lock.acquire(timeout=0.5):
                if self._cancelled.is_set():
                    self._set(AuthState.SIGNED_OUT, "Sign-in cancelled.")
                    return
                if time.monotonic() > deadline:
                    self._set(AuthState.FAILED,
                              "A backup is using the iCloud session. Try again shortly.")
                    return
            try:
                engine = self.engine()
            except IcloudpdNotFound as exc:
                self._set(AuthState.FAILED, str(exc))
                return
            if self._cancelled.is_set():
                self._set(AuthState.SIGNED_OUT, "Sign-in cancelled.")
                return
            if password:
                if self.password_store is None:
                    self._set(AuthState.FAILED, "Windows Credential Manager is not available, so "
                                                "the password cannot be handed to iCloud safely.")
                    return
                previous = self.password_store.get_secret(secret)
                self.password_store.set_secret(secret, password)
                stored_now = True
            outcome = self._run_auth_process(engine, interactive=True)
            if stored_now and Ev.AUTH_FAILED in outcome["events"]:
                # Apple refused it: keep the password that was saved before, if any
                stored_now = False
                if previous is not None:
                    self.password_store.set_secret(secret, previous)
                else:
                    self.password_store.delete_secret(secret)
            self._finish(outcome)
        except Exception as exc:  # never leave the GUI waiting
            log.exception("Sign-in failed unexpectedly")
            self._set_safely(AuthState.FAILED, f"Sign-in failed: {type(exc).__name__}")
        finally:
            self._proc = None
            if stored_now and not remember and self.password_store:
                self.password_store.delete_secret(secret)
            self.session_lock.release()

    def _set_safely(self, state: AuthState, message: str, **extra) -> None:
        try:
            self._set(state, message, **extra)
        except InvalidTransition:
            if self._apple_id:       # e.g. a good check after "expired": backups wait for this
                self.on_db_status(self._apple_id, DB_STATUS[state])
            self._force(state, message, **extra)

    # ------------------------------------------------------------- shared runner
    def _run_auth_process(self, engine: IcloudpdInfo, *, interactive: bool) -> dict:
        settings = self._settings
        outcome: dict = {"events": set(), "first_error": None, "needs_2fa": False}
        sms: list[tuple[str, str]] = []

        def on_event(ev: Event) -> None:
            outcome["events"].add(ev.kind)
            if ev.kind in FRIENDLY and outcome["first_error"] is None and ev.kind != Ev.KEYRING_ERROR:
                outcome["first_error"] = ev.kind
            if ev.kind in (Ev.AUTH_2FA_REQUIRED, Ev.AUTH_2SA_REQUIRED):
                outcome["needs_2fa"] = True
                if not interactive:
                    proc.stop()
            elif ev.kind == Ev.DEVICE_OPTION:
                sms.append((ev.data["key"], ev.data["label"].strip()))
            elif ev.kind == Ev.AUTH_SECURITY_KEY and interactive:
                self._set_safely(AuthState.NEEDS_SECURITY_KEY,
                                 "Insert your security key and touch it.")
            elif ev.kind == Ev.ADP_APPROVAL_WAITING and interactive:
                self._set_safely(AuthState.WAITING_APPROVAL,
                                 "Approve the iCloud web access request on your iPhone or iPad.")

        def on_prompt(prompt: Prompt, text: str) -> None:
            if not interactive or prompt in (Prompt.PASSWORD, Prompt.SAVE_PASSWORD):
                outcome["password_prompt"] = prompt == Prompt.PASSWORD
                proc.stop()
                return
            if prompt == Prompt.TWO_STEP_DEVICE:
                proc.send_line("0")  # legacy two-step: send to the first trusted device
                return
            via_sms = prompt in (Prompt.SMS_CODE, Prompt.TWO_STEP_CODE)
            msg = ("Enter the 6-digit code sent by text message." if via_sms else
                   "Enter the 6-digit verification code shown on your iPhone or other Apple device.")
            # one notification that already carries the SMS details
            self._set_safely(AuthState.NEEDS_CODE, msg,
                             sms_options=[] if via_sms else list(sms), code_via_sms=via_sms)

        args = auth_args(self._apple_id, self.session_dir, settings)
        proc = IcloudpdProcess(engine.command, args, on_event=on_event, on_prompt=on_prompt)
        self._proc = proc
        proc.start()
        if interactive and self._cancelled.is_set():
            proc.stop()
        try:
            outcome["code"] = proc.wait(timeout=15 * 60)
        except Exception:
            outcome["code"] = -1
        outcome["stopped"] = proc.stop_requested
        return outcome

    def _finish(self, o: dict) -> None:
        events = o["events"]
        if o.get("code") == 0 and Ev.AUTH_SUCCESS in events or (
                o.get("code") == 0 and not o.get("first_error") and not o.get("stopped")):
            self._set_safely(AuthState.SIGNED_IN, "Signed in to iCloud.")
        elif o.get("password_prompt") or Ev.AUTH_NO_SESSION in events:
            self._set_safely(AuthState.NEEDS_PASSWORD, FRIENDLY[Ev.AUTH_NO_SESSION])
        elif o.get("first_error"):
            self._set_safely(AuthState.FAILED, FRIENDLY[o["first_error"]])
        elif o.get("stopped"):
            self._set_safely(AuthState.SIGNED_OUT, "Sign-in cancelled.")
        else:
            self._set_safely(AuthState.FAILED, "Sign-in did not finish. Details are in the log.")

    # ------------------------------------------------------------- background check
    def check_session(self, apple_id: str, settings=None) -> AuthState:
        """Non-interactive: is the saved session still valid? Never prompts the user.
        Pass `settings` when calling from a thread other than the one owning the database."""
        # Every check is a sign-in to Apple, and Apple starts refusing sign-ins that come
        # too often: never run one beside a sign-in or another check of this account.
        if self.busy or not self._check_running.acquire(blocking=False):
            return self.status.state
        try:
            self._apple_id = normalize_apple_id(apple_id)
            self._settings = settings if settings is not None else self.settings_provider()
            self._check(self._run_check())
        except Exception:  # the page waits for an answer
            log.exception("Session check failed unexpectedly")
            self._report_current("The iCloud session could not be checked. Details are in the log.")
        finally:
            self._check_running.release()
        return self.status.state

    def _run_check(self) -> dict | None:
        if not self.session_lock.acquire(timeout=30):
            return None
        try:
            if self.busy:            # a sign-in started while the lock was awaited
                return None
            return self._run_auth_process(self.engine(), interactive=False)
        finally:
            self._proc = None
            self.session_lock.release()

    def _check(self, o: dict | None) -> None:
        if o is None:
            self._report_current("The iCloud session is in use. Try again shortly.")
        elif o["needs_2fa"] or o.get("password_prompt") or Ev.AUTH_NO_SESSION in o["events"]:
            self._set_safely(AuthState.EXPIRED, "Your iCloud sign-in has expired. Sign in again "
                                                "to continue backing up.")
        elif o.get("code") == 0:
            self._set_safely(AuthState.SIGNED_IN, "Signed in to iCloud.")
        elif o.get("first_error") in (Ev.CONNECTION_ERROR, Ev.SERVICE_UNAVAILABLE,
                                      Ev.APPLE_REFUSING):
            self._report_current(FRIENDLY[o["first_error"]])   # keep the previous state
        elif o.get("first_error"):
            self._set_safely(AuthState.FAILED, FRIENDLY[o["first_error"]])
        else:
            self._report_current("The iCloud session could not be checked. Details are in the log.")

    def _report_current(self, message: str) -> None:
        """Say something without changing the sign-in state, here or in the database: the
        record may say more than this window knows (e.g. that the session has expired)."""
        with self._lock:
            self.status = AuthStatus(self.status.state, message, self.status.sms_options)
            snapshot = AuthStatus(**vars(self.status))
        self.on_change(snapshot)

    # ------------------------------------------------------------- sign out
    def sign_out(self, apple_id: str, *, forget_password: bool = True,
                 only_own_files: bool = False) -> None:
        """Delete the local iCloud session files (and optionally the saved password).

        only_own_files: the folder is shared with other accounts (the legacy session
        folder), so remove only the two files icloudpd names after this Apple ID."""
        self._apple_id = normalize_apple_id(apple_id)
        self.cancel()
        with self.session_lock:
            if only_own_files:
                cookie = re.sub(r"\W", "", self._apple_id)   # as icloudpd/pyicloud name it
                for name in (cookie, cookie + ".session"):
                    (self.session_dir / name).unlink(missing_ok=True)
            else:
                self._remove_all_session_files()
        if forget_password and self.password_store:
            self.password_store.delete_secret(apple_id_secret_name(self._apple_id))
        self._set_safely(AuthState.SIGNED_OUT, "Signed out.")

    def _remove_all_session_files(self) -> None:
        for item in self.session_dir.iterdir():
            # "accounts" holds the other accounts' own session folders (in the legacy folder).
            if item.name in (".session.lock", "accounts"):
                continue
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
