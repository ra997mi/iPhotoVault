"""Everything Home shows for the states a worker can report, pinned word for word."""

import pytest

pytest.importorskip("PySide6")

from tests.test_gui import gctx, window  # noqa: F401
from tests.test_home import home  # noqa: F401

NEXT = "2030-01-01T03:00:00+00:00"
CARDS = ("c_icloud", "c_auth", "c_photos", "c_videos", "c_total", "c_pending", "c_failed", "c_last",
         "c_next", "c_speed")


def shown(page) -> dict:
    colour = {v: k for k, v in type(page.dot).COLORS.items()}
    out = {name: (getattr(page, name).value.text(), getattr(page, name).caption.text())
           for name in CARDS}
    out.update(headline=page.headline.text(), detail=page.detail.text(), dot=colour[page.dot.styleSheet().split("background:")[1][:7]],
               action=(page._action, page.main_action.text(), page.main_action.isEnabled()),
               retry=(page.b_retry.isVisibleTo(page.details), page.b_retry.isEnabled()),
               full=page.b_full.isEnabled())
    return out


@pytest.fixture
def fixed(home, gctx, monkeypatch):
    """Home of an account whose texts do not depend on the clock or the machine."""
    win, page = home
    monkeypatch.setattr("app.gui.pages.dashboard.human_time", lambda iso, **k: f"<{iso[:4]}>" if iso else "—")
    year = win.ctx.sync.last_successful()["completed_at"][:4]
    return win, page, f"<{year}>"


def base(year) -> dict:
    return {
        "c_icloud": ("Connected", "me@example.com"), "c_auth": ("Signed in", year),
        "c_photos": ("12", "0 RAW"), "c_videos": ("1", "+ 0 Live Photo videos"),
        "c_total": ("13", "verified with SHA-256"), "c_pending": ("—", "known during a full scan"),
        "c_failed": ("0", "retried automatically"), "c_last": (year, ""),
        "c_next": ("—", "every 30 min"), "c_speed": ("—", ""),
        "headline": "Your photos are backed up", "dot": "good",
        "detail": f"Last backup {year} · next after the backup that is running now",
        "action": ("sync", "Back up now", True), "retry": (False, True), "full": True}


STATES = {
    "idle": ({"status": "idle", "next_run_at": NEXT},
             {"detail": "Last backup {year} · next <2030>", "c_next": ("<2030>", "every 30 min")}),
    "idle, nothing planned": ({"status": "idle"}, {}),
    "downloading": (
        {"status": "syncing", "progress": {"phase": "downloading", "downloaded": 1234, "expected": 20,
                                           "current": "IMG_1.HEIC", "speed_bps": 2_000_000}},
        {"headline": "Backing up", "detail": "1,234 file(s) downloaded this run · IMG_1.HEIC",
         "dot": "busy", "action": ("pause", "Pause", True), "retry": (False, False), "full": False,
         "c_pending": ("≈ 7", "of 20 items in iCloud"), "c_speed": ("1.9 MB/s", "")}),
    "verifying": ({"status": "syncing", "progress": {"phase": "verifying"}},
                  {"headline": "Verifying downloaded files", "detail": "0 file(s) downloaded this run",
                   "dot": "busy", "action": ("pause", "Pause", True), "retry": (False, False),
                   "full": False}),
    "albums": ({"status": "syncing", "progress": {"phase": "albums"}},
               {"headline": "Reading album information", "detail": "0 file(s) downloaded this run",
                "dot": "busy", "action": ("pause", "Pause", True), "retry": (False, False),
                "full": False}),
    "another account's progress": (
        {"status": "syncing", "progress": {"account_id": 99, "phase": "albums", "downloaded": 5}},
        {"headline": "Backing up", "detail": "0 file(s) downloaded this run", "dot": "busy",
         "action": ("pause", "Pause", True), "retry": (False, False), "full": False}),
    "paused": ({"status": "paused", "paused": True, "message": "why", "next_run_at": NEXT},
               {"headline": "Paused", "detail": "why", "dot": "warn",
                "action": ("resume", "Resume", True)}),
    "sign-in needed": ({"status": "auth_required", "message": "expired"},
                       {"headline": "iCloud sign-in needed", "detail": "expired", "dot": "bad",
                        "action": ("account", "Sign in", True), "c_icloud": ("Sign-in needed", "me@example.com")}),
    "paused beats sign-in": ({"status": "auth_required", "paused": True, "message": ""},
                             {"headline": "iCloud sign-in needed", "detail": "", "dot": "bad",
                              "action": ("resume", "Resume", True),
                              "c_icloud": ("Sign-in needed", "me@example.com")}),
    "offline": ({"status": "waiting_network", "message": "No internet"},
                {"headline": "Waiting for internet", "detail": "No internet", "dot": "warn",
                 "c_icloud": ("Offline", "me@example.com")}),
    "drive gone": ({"status": "waiting_destination", "message": "Reconnect"},
                   {"headline": "Backup drive not available", "detail": "Reconnect", "dot": "bad",
                    "action": ("account", "Choose folder", True)}),
    "error": ({"status": "error", "message": "broken", "last_result": {"failed": 3}, "next_run_at": NEXT},
              {"headline": "Last backup had a problem", "detail": "broken", "dot": "bad",
               "c_failed": ("3", "retried automatically"), "retry": (True, True),
               "c_next": ("<2030>", "every 30 min")}),
    "unknown": ({"status": "something new", "icloud_items": 14},
                {"headline": "something new", "detail": "", "dot": "idle",
                 "c_pending": ("≈ 1", "of 14 items in iCloud")}),
}


@pytest.mark.parametrize("name", STATES)
def test_home_for_every_state(fixed, name):
    win, page, year = fixed
    state, expected = STATES[name]
    page.refresh(state)
    want = {**base(year), **expected}
    want["detail"] = want["detail"].replace("{year}", year)
    assert shown(page) == want


def test_home_reads_its_own_account_from_the_list(fixed):
    win, page, year = fixed
    me = win.ctx.account_id
    page.refresh({"status": "syncing", "message": "other", "next_run_at": NEXT,
                  "last_result": {"failed": 9}, "accounts": [
                      {"id": me, "name": "Me", "status": "error", "message": "mine",
                       "last_result": {"failed": 2}, "next_run_at": None}]})
    assert shown(page) == {**base(year), "headline": "Last backup had a problem", "detail": "mine",
                           "dot": "bad", "c_failed": ("2", "retried automatically"), "retry": (True, True)}


def test_home_without_a_worker(fixed, monkeypatch):
    win, page, year = fixed
    monkeypatch.setattr(win.client, "is_alive", lambda: False)
    page.refresh({"status": "syncing", "progress": {"phase": "albums"}})
    assert shown(page) == {
        **base(year), "headline": "Background backup is not running", "dot": "idle",
        "detail": "Backups only run while the background worker is running. It starts automatically "
                  "when you sign in to Windows.",
        "action": ("_start_worker", "Start background backup", True), "retry": (False, False),
        "full": False}


def test_home_before_setup(fixed, gctx):
    win, page, year = fixed
    gctx.accounts.update_profile(win.ctx.account_id, backup_folder="")
    page.refresh({"status": "idle", "message": "Choose"})
    got = shown(page)
    assert (got["headline"], got["detail"], got["action"]) == \
        ("Set up iPhotoVault", "Choose", ("_setup", "Set up", True))
    assert not page.b_open.isEnabled()


@pytest.mark.parametrize("status,sign_in,connection", [
    ("expired", "Expired", "Not connected"), ("failed", "Failed", "Not connected"),
    ("needs_mfa", "Code needed", "Not connected"), ("authenticating", "Signing in…", "Not connected"),
    ("signed_out", "Signed out", "Not connected")])
def test_home_shows_the_sign_in(fixed, gctx, status, sign_in, connection):
    win, page, year = fixed
    gctx.accounts.set_auth_status(win.ctx.account_id, status)
    page.refresh({"status": "idle"})
    assert shown(page) == {**base(year), "c_auth": (sign_in, year),
                           "c_icloud": (connection, "me@example.com")}


@pytest.mark.parametrize("auto_sync,enabled,caption,why", [
    (False, 1, "automatic sync off", "automatic backups are off (Settings)"),
    (True, 0, "off for this account", "this account is not in automatic backups (turn on "
     "“Include in automatic backups” on the Account page)")])
def test_home_with_automatic_backups_off(fixed, gctx, auto_sync, enabled, caption, why):
    win, page, year = fixed
    gctx.settings_service.update(auto_sync=auto_sync)
    gctx.accounts.update_profile(win.ctx.account_id, enabled=enabled)
    page.refresh({"status": "idle", "next_run_at": NEXT})
    assert shown(page) == {**base(year), "detail": f"Last backup {year} · {why}",
                           "c_next": ("—", caption)}


def test_home_without_the_drive(fixed, monkeypatch):
    win, page, year = fixed

    def gone(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr("shutil.disk_usage", gone)
    page.refresh({"status": "idle"})
    assert (page.c_free.value.text(), page.c_free.caption.text()) == ("—", "drive not available")
