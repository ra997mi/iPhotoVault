"""What the window shows and what its buttons do match the real state: expired sign-ins,
unfinished backups, the account on screen, closing dialogs half-way."""

import threading

import pytest

pytest.importorskip("PySide6")

from app.icloud.auth import AuthState  # noqa: E402
from tests.test_gui import family, gctx, window  # noqa: E402,F401
from tests.test_home import home  # noqa: E402,F401
from tests.test_icloud_viewer import FakeLibrary, fake_library  # noqa: E402,F401
from tests.test_setup_wizard import commands, fresh  # noqa: E402,F401


def me(ctx):
    return ctx.accounts.get_by_identifier("me@example.com")["id"]


# ------------------------------------------------ Home
def test_home_says_there_is_no_backup_yet(home, family):
    win, page = home
    win.ctx.db.execute("DELETE FROM sync_history")
    win.ctx.db.execute("DELETE FROM sync_jobs")
    page.refresh({"status": "idle"})
    assert page.headline.text() == "No backup yet"


@pytest.mark.parametrize("status,downloaded,failed,text", [
    ("cancelled", 3, 0, "Last backup did not finish"),
    ("completed", 3, 2, "Some files could not be downloaded")])
def test_home_does_not_call_an_unfinished_backup_safe(home, status, downloaded, failed, text):
    win, page = home
    sync = win.ctx.sync
    job = sync.create_job("incremental", win.ctx.account_id)
    sync.set_status(job, status)
    sync.record_history(job_id=job, started_at="2026-01-01T00:00:00+00:00",
                        completed_at="2026-01-01T00:01:00+00:00", files_found=5,
                        files_downloaded=downloaded, files_failed=failed, bytes_downloaded=1,
                        succeeded=status == "completed")
    page.refresh({"status": "idle"})
    assert page.headline.text() == text


def test_home_offers_retry_for_failed_downloads(home):
    win, page = home
    page.details_button.click()
    page.refresh({"status": "idle", "last_result": {"outcome": "partial", "failed": 3}})
    assert page.b_retry.isVisible()


def test_home_while_another_account_is_backing_up(gctx, family, qtbot, window, monkeypatch):
    gctx.accounts.update_profile(family, enabled=1)
    win = window()
    monkeypatch.setattr(win.client, "is_alive", lambda: True)
    win.select_account(family)
    state = {"status": "syncing", "next_run_at": None, "accounts": [
        {"id": me(gctx), "name": "Dad", "status": "syncing"},
        {"id": family, "name": "Sara", "status": "idle"}]}
    page = win.pages["dashboard"]
    page.refresh(state)
    assert "Include in automatic backups" not in page.detail.text()
    state["accounts"][1]["next_run_at"] = "2030-01-01T03:00:00+00:00"
    page.refresh(state)
    assert "next" in page.detail.text() and page.c_next.value.text() != "—"


def test_next_backup_of_another_account_is_not_shown_as_ones_own(gctx, family, window):
    win = window()
    page = win.pages["dashboard"]
    page.refresh({"status": "idle", "next_run_at": "2030-01-01T03:00:00+00:00", "accounts": [
        {"id": me(gctx), "name": "Dad", "status": "engine_missing", "next_run_at": None},
        {"id": family, "name": "Sara", "status": "idle", "next_run_at": "2030-01-01T03:00:00+00:00"}]})
    assert page.c_next.value.text() == "—"


def test_a_stopped_worker_can_be_started_while_paused(home, monkeypatch):
    win, page = home
    monkeypatch.setattr(win.client, "is_alive", lambda: False)
    page.refresh({"paused": True, "status": "stopped"})
    assert page.main_action.text() == "Start background backup"


# ------------------------------------------------ Account page
def test_account_page_notices_an_expired_sign_in(gctx, qtbot, window):
    win = window()
    win.show()
    win.go("account")
    page = win.pages["account"]
    page.name.setText("Edited, not saved")
    assert not page.b_sign_in.isVisible()
    gctx.accounts.set_auth_status(win.ctx.account_id, "expired")      # the worker
    win.refresh()
    assert page.auth.status.state == AuthState.EXPIRED
    assert page.b_sign_in.isVisible() and page.password.isVisible()
    assert page.name.text() == "Edited, not saved"


def test_automatic_backups_switch_works_at_once(gctx, qtbot, window):
    win = window()
    win.show()
    win.go("account")
    page = win.pages["account"]
    before = page.enabled.isChecked()
    page.enabled.click()
    assert bool(gctx.accounts.get(win.ctx.account_id)["enabled"]) is not before
    assert commands(gctx)[-1][0] == "accounts_changed"


# ------------------------------------------------ backup buttons
def test_activity_buttons_act_on_the_account_shown(gctx, family, qtbot, window):
    from PySide6.QtWidgets import QPushButton
    gctx.accounts.set_auth_status(family, "authenticated")
    win = window()
    win.select_account(family)
    buttons = {b.text(): b for b in win.pages["activity"].findChildren(QPushButton)}
    for text, command in (("Sync now", "sync_now"), ("Verify library", "verify"),
                          ("Retry failed", "retry_failed"), ("Refresh albums", "albums")):
        buttons[text].click()
        assert commands(gctx)[-1] == (command, {"account_id": family})


def test_back_up_now_without_a_sign_in_leads_to_it(gctx, qtbot, window):
    win = window()
    gctx.accounts.set_auth_status(win.ctx.account_id, "expired")
    sent = len(commands(gctx))
    win.back_up_now()
    assert win.current_page() is win.pages["account"]
    assert [c for c, _ in commands(gctx)[sent:] if c in ("sync_now", "full_scan")] == []


# ------------------------------------------------ switching accounts
def test_details_of_another_account_are_not_kept(gctx, family, qtbot, window):
    win = window()
    win.show()
    win.go("photos")
    browser = win.pages["photos"].browser
    qtbot.waitUntil(lambda: browser.model.count() == 12, timeout=5000)
    browser.view.setCurrentIndex(browser.model.index_of(0))
    assert browser._current is not None
    win.select_account(family)
    assert browser._current is None and not browser.details.isVisible()


# ------------------------------------------------ changing the folder
def test_esc_while_copying_stops_the_copy(gctx, qtbot, window, monkeypatch, tmp_path):
    from app.gui.pages.storage import ChangeFolderDialog
    win = window()
    dialog = ChangeFolderDialog(win, win.pages["storage"])
    dialog.show()
    running = type("T", (), {"cancel": threading.Event(), "isRunning": lambda self: True})()
    dialog.thread = running
    dialog.reject()
    assert running.cancel.is_set() and dialog.isVisible()
    running.isRunning = lambda: False
    dialog.reject()
    assert not dialog.isVisible()


def test_photos_open_from_the_new_folder_after_a_move(gctx, qtbot, window, monkeypatch, tmp_path):
    from app.gui.pages import storage
    win = window()
    win.show()
    win.go("photos")
    browser = win.pages["photos"].browser
    qtbot.waitUntil(lambda: browser.model.count() == 12, timeout=5000)
    monkeypatch.setattr(storage.QMessageBox, "information", lambda *a: None)
    dialog = storage.ChangeFolderDialog(win, win.pages["storage"])
    dialog.path.setText(str(tmp_path / "Moved"))
    dialog._start()
    qtbot.waitUntil(lambda: win.ctx.settings.backup_folder == str(tmp_path / "Moved"), timeout=20000)
    qtbot.waitUntil(lambda: browser.model.root == tmp_path / "Moved", timeout=5000)


# ------------------------------------------------ setup wizard
def wizard_at_sign_in(fresh, qtbot, tmp_path):
    ctx, make = fresh
    win = make()
    win.show()
    qtbot.waitUntil(lambda: win.setup_wizard is not None, timeout=3000)
    wiz = win.setup_wizard
    wiz.next_button.click()
    wiz.apple_id.setText("me@example.com")
    wiz.next_button.click()
    wiz.folder.setText(str(tmp_path / "Backup"))
    wiz.next_button.click()
    assert wiz.steps.currentWidget() is wiz.sign_in_step
    return ctx, wiz


def test_sign_in_later_stops_a_running_sign_in(fresh, qtbot, fake_cloud, tmp_path):
    fake_cloud.set(auth="2fa")
    ctx, wiz = wizard_at_sign_in(fresh, qtbot, tmp_path)
    wiz.password.setText("pw-123456")
    wiz.sign_in_button.click()
    qtbot.waitUntil(lambda: wiz.code_row.isVisible(), timeout=20000)
    wiz.later_button.click()
    qtbot.waitUntil(lambda: not wiz.auth.busy, timeout=20000)      # the session is free again


def test_wizard_keeps_the_automatic_switch_when_closed(fresh, qtbot, tmp_path):
    ctx, wiz = wizard_at_sign_in(fresh, qtbot, tmp_path)
    wiz.later_button.click()
    wiz.automatic.click()
    wiz.reject()                                                    # the X in the title bar
    assert ctx.accounts.get(wiz.account_id)["enabled"] == 1


# ------------------------------------------------ iCloud page
def test_only_missing_looks_further_when_everything_loaded_is_backed_up(gctx, qtbot, window,
                                                                        fake_library):
    a = me(gctx)
    for i in range(20, 230):
        gctx.media.record_local_file(a, local_path=f"Photos\\2025\\2025-03\\IMG_{i:04}.HEIC",
                                     media_type="photo", asset_version="original",
                                     file_size=1000 + i, mtime_ns=1, sha256=f"{i:064x}",
                                     capture_date="2025-03-01")
    gctx.media.record_local_file(a, local_path="Videos\\VID_9999.MOV", media_type="video",
                                 asset_version="original", file_size=7777, mtime_ns=1,
                                 sha256="e" * 64, capture_date="2025-03-01")
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    page.only_missing.setChecked(True)
    qtbot.waitUntil(lambda: page.model.rowCount() == 230, timeout=5000)
    assert sum(not page.view.isRowHidden(r) for r in range(230)) == 20


def test_icloud_page_comes_back_after_signing_in(gctx, qtbot, window, monkeypatch):
    made = []

    def factory(ctx):
        made.append(FakeLibrary(ctx, expired=not made))
        return made[-1]

    monkeypatch.setattr("app.gui.pages.icloud.LIBRARY_FACTORY", factory)
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.sign_in_button.isVisible(), timeout=5000)
    win.go("dashboard")
    win.go("icloud")
    assert len(made) == 1                               # nothing changed: Apple is not asked again
    page.sign_in_button.click()
    gctx.db.execute("UPDATE accounts SET auth_status='authenticated', "
                    "last_authenticated='2031-01-01T00:00:00+00:00'")
    win.go("icloud")
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)


def test_icloud_badges_follow_a_finished_backup(gctx, qtbot, window, fake_library):
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    assert not page.model.in_backup(1)
    win.go("dashboard")
    gctx.media.record_local_file(me(gctx), local_path="Photos\\2025\\2025-03\\IMG_0228.HEIC",
                                 media_type="photo", asset_version="original", file_size=1228,
                                 mtime_ns=1, sha256="d" * 64, capture_date="2025-03-01")
    win.go("icloud")
    assert page.model.in_backup(1)


# ------------------------------------------------ dates
def test_old_photos_and_local_months():
    from datetime import datetime, timezone
    from app.gui.tiles import month_title
    from app.gui.widgets import human_time, utc_midnight
    assert "1965" in human_time("1965-06-10T12:00:00+00:00", relative=False)
    assert month_title("1965-06-10T12:00:00+00:00") == "June 1965"
    first = datetime(2025, 6, 1, 0, 30).astimezone(timezone.utc)      # half past midnight here
    assert month_title(first.isoformat(timespec="seconds")) == "June 2025"
    assert utc_midnight(2025, 6, 1) <= first.isoformat(timespec="seconds") < utc_midnight(2025, 6, 2)
    assert utc_midnight(1960, 1, 1).startswith(("1959-12-31", "1960-01-01"))


def test_edited_filter_can_be_combined_with_a_search(gctx):
    a = me(gctx)
    for i, (name, version) in enumerate((("IMG_1-adjusted.JPG", "adjusted"), ("IMG_1.JPG", "original"),
                                         ("IMG_2-adjusted.JPG", "adjusted"))):
        gctx.media.record_local_file(a, local_path=f"Photos\\{name}", media_type="photo",
                                     asset_version=version, file_size=9, mtime_ns=1,
                                     sha256=f"{i + 900:064x}", capture_date="2025-03-01")
    assert [r["filename"] for r in gctx.media.search(text="IMG_1", version="adjusted")] == \
        ["IMG_1-adjusted.JPG"]
