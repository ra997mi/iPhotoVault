"""Home page: one main button that follows the state, 4 key numbers, details folded away."""

import json

import pytest

pytest.importorskip("PySide6")

from tests.test_gui import family, gctx, window  # noqa: E402,F401


@pytest.fixture
def home(gctx, window, monkeypatch):
    win = window()
    win.show()
    monkeypatch.setattr(win.client, "is_alive", lambda: True)   # as if the worker runs
    win.go("dashboard")
    return win, win.pages["dashboard"]


def last_command(ctx):
    row = ctx.db.query_one("SELECT command, payload FROM worker_commands ORDER BY id DESC LIMIT 1")
    return row[0], json.loads(row[1]) if row[1] else None


def test_home_shows_four_numbers_and_folds_the_rest(home):
    win, page = home
    assert page.title_label.text() == "Home"
    assert [c.title.text() for c in page.main_cards] == \
        ["Photos", "Videos", "Backup size", "Free space"]
    assert not page.details.isVisible()
    page.details_button.click()
    assert page.details.isVisible()
    assert page.c_icloud.isVisible() and page.c_failed.isVisible()


@pytest.mark.parametrize("state,text,command", [
    ({"status": "idle"}, "Back up now", "sync_now"),
    ({"status": "syncing"}, "Pause", "pause"),
    ({"status": "paused", "paused": True}, "Resume", "resume"),
    ({"status": "error"}, "Back up now", "sync_now"),
])
def test_one_main_button_follows_the_state(home, gctx, state, text, command):
    win, page = home
    page.refresh(state)
    assert page.main_action.text() == text
    assert page.main_action.isEnabled()
    page.main_action.click()
    sent, payload = last_command(gctx)
    assert sent == command
    if command == "sync_now":
        assert payload == {"account_id": win.ctx.account_id}


def test_main_button_leads_to_the_fix(home):
    win, page = home
    page.refresh({"status": "auth_required"})
    assert page.main_action.text() == "Sign in"
    page.main_action.click()
    assert win.current_page() is win.pages["account"]


def test_worker_not_running_offers_to_start_it(home, monkeypatch):
    win, page = home
    monkeypatch.setattr(win.client, "is_alive", lambda: False)
    page.refresh({})
    assert page.main_action.text() == "Start background backup"


def test_idle_says_when_the_last_and_next_backups_are(home):
    win, page = home
    page.refresh({"status": "idle", "next_run_at": "2030-01-01T03:00:00+00:00"})
    assert page.headline.text() == "Your photos are backed up"
    assert "Last backup" in page.detail.text() and "next" in page.detail.text().lower()


def test_idle_names_the_account_switch_when_only_it_is_off(home, gctx):
    """Settings > Back up automatically is on, but the account is out of automatic backups:
    the worker has no next run for it, and Home must say which switch to turn on."""
    win, page = home
    gctx.accounts.update_profile(win.ctx.account_id, enabled=0)
    page.details_button.click()
    page.refresh({"status": "idle", "next_run_at": "2030-01-01T03:00:00+00:00"})
    assert "Include in automatic backups" in page.detail.text()
    assert "next" not in page.detail.text().lower()
    assert page.c_next.value.text() == "—"
    assert "this account" in page.c_next.caption.text()


def test_idle_says_settings_switch_is_off(home, gctx):
    win, page = home
    gctx.settings_service.update(auto_sync=False)
    page.refresh({"status": "idle"})
    assert "Settings" in page.detail.text()


def test_retry_failed_only_when_something_failed(home, gctx):
    win, page = home
    page.details_button.click()
    page.refresh({"status": "idle"})
    assert not page.b_retry.isVisible()
    gctx.db.execute("UPDATE media SET download_status='failed' WHERE id=(SELECT MIN(id) FROM media)")
    page.refresh({"status": "idle"})
    assert page.b_retry.isVisible()


def test_dashboard_says_whose_backup_it_waits_for(gctx, family, qtbot, window, monkeypatch):
    win = window()
    monkeypatch.setattr(win.client, "is_alive", lambda: True)
    win.select_account(family)
    me = gctx.accounts.get_by_identifier("me@example.com")["id"]
    state = {"status": "syncing", "accounts": [
        {"id": me, "name": "Dad", "apple_id": "me@example.com", "status": "syncing"},
        {"id": family, "name": "Sara", "apple_id": "sara@example.com", "status": "idle",
         "queued": True}]}
    dash = win.pages["dashboard"]
    dash.refresh(state)
    assert dash.headline.text() == "Waiting for Dad's backup to finish"
