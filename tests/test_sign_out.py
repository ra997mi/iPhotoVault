"""Signing out waits for a backup to let go of the session (up to 30 s): the window must stay
usable meanwhile, and say when it did not work."""

import threading

import pytest

pytest.importorskip("PySide6")

from app.workers.locks import LockTimeout
from tests.test_gui import gctx, window  # noqa: F401


@pytest.fixture
def page(window, monkeypatch):
    win = window()
    win.go("account")
    monkeypatch.setattr("app.gui.pages.account.confirm", lambda *a: True)
    page = win.pages["account"]
    assert page.state_label.text() == "Signed in"
    return page


def test_the_window_does_not_wait(page, qtbot, monkeypatch):
    go, on_thread = threading.Event(), []
    real = page.auth.sign_out

    def slow(apple_id):
        on_thread.append(threading.current_thread() is threading.main_thread())
        go.wait(5)
        real(apple_id)

    monkeypatch.setattr(page.auth, "sign_out", slow)
    page._sign_out()
    try:
        assert not page.b_sign_out.isEnabled() and "Signing out" in page.message.text()
    finally:
        go.set()
    qtbot.waitUntil(lambda: page.state_label.text() == "Signed out", timeout=5000)
    assert on_thread == [False]
    row = page.win.ctx.accounts.get(page.win.ctx.account_id)
    assert row["auth_status"] == "signed_out"


def test_a_failed_sign_out_is_said(page, qtbot, monkeypatch):
    def locked(apple_id):
        raise LockTimeout("Could not lock .session.lock")

    monkeypatch.setattr(page.auth, "sign_out", locked)
    page._sign_out()
    qtbot.waitUntil(lambda: "Could not sign out" in page.message.text(), timeout=5000)
    assert page.state_label.text() == "Signed in"        # nothing has changed
    assert page.b_sign_out.isEnabled()
