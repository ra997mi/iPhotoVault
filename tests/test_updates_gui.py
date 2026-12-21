"""The window's side of updates: banner texts, Update now, Not now, About, the setting,
and closing when Setup takes over."""
import json

from app.gui import update_banner
from app.workers.ipc import WorkerChannel
from tests.test_gui import gctx, window  # noqa: F401

OFFER = {"version": "1.2.0", "notes": "**New** things", "installable": True,
         "page_url": "https://github.com/ra997mi/iPhotoVault/releases/tag/v1.2.0",
         "setup_url": "u", "setup_name": "iPhotoVault-Setup-1.2.0.exe", "sums_url": "s", "sig_url": "g"}


def publish(ctx, **values):
    WorkerChannel(ctx.db).publish(**values)


def sent(ctx, command):
    rows = ctx.db.query_all("SELECT payload FROM worker_commands WHERE command=?", (command,))
    return [json.loads(r["payload"]) if r["payload"] else {} for r in rows]


def home(win):
    win.show()
    win.go("dashboard")
    win.refresh()
    return win.pages["dashboard"].update_banner


def test_banner_hidden_without_offer(gctx, qtbot, window):
    assert not home(window()).isVisible()


def test_offer_update_now_and_not_now(gctx, qtbot, window, monkeypatch):
    monkeypatch.setattr("app.workers.launcher.ensure_worker_running", lambda client: False)
    publish(gctx, update_available=OFFER)
    win = window()
    win.window_settings.remove(update_banner.DISMISSED_KEY)
    b = home(win)
    assert b.isVisible() and b.text.text() == "iPhotoVault 1.2.0 is available."
    assert b.update_now.isVisible() and b.whats_new.isVisible() and not b.download.isVisible()
    b.update_now.click()
    assert sent(gctx, "install_update") == [{"version": "1.2.0", "stop_backup": False}]
    b.not_now.click()
    assert not b.isVisible()
    publish(gctx, update_available={**OFFER, "version": "1.3.0"})
    win.refresh()
    assert b.isVisible()                                  # a newer version shows again
    win.window_settings.remove(update_banner.DISMISSED_KEY)


def test_update_now_asks_when_backup_running(gctx, qtbot, window, monkeypatch):
    monkeypatch.setattr("app.workers.launcher.ensure_worker_running", lambda client: False)
    monkeypatch.setattr(update_banner, "ask_backup_choice", lambda parent: "stop")
    publish(gctx, update_available=OFFER, status="syncing")
    win = window()
    win.window_settings.remove(update_banner.DISMISSED_KEY)
    b = home(win)
    b.update_now.click()
    assert sent(gctx, "install_update") == [{"version": "1.2.0", "stop_backup": True}]
    monkeypatch.setattr(update_banner, "ask_backup_choice", lambda parent: None)
    b.update_now.click()
    assert len(sent(gctx, "install_update")) == 1        # Cancel sends nothing


def test_progress_error_and_portable_texts(gctx, qtbot, window):
    win = window()
    win.window_settings.remove(update_banner.DISMISSED_KEY)
    b = home(win)
    publish(gctx, update_available=OFFER, update_pending={"version": "1.2.0", "stop_backup": False},
            update_progress={"stage": "downloading", "done": 50, "total": 200})
    b.refresh(win.client.state())
    assert b.text.text() == "Updating to 1.2.0: downloading (25%)" and b.cancel.isVisible()
    publish(gctx, update_pending=None, update_progress=None, update_error="The download was interrupted")
    b.refresh(win.client.state())
    assert b.text.text() == "The update was not installed: The download was interrupted"
    assert b.try_again.isVisible()
    publish(gctx, update_error=None, update_available={**OFFER, "installable": False})
    b.refresh(win.client.state())
    assert b.download.isVisible() and not b.update_now.isVisible()


def test_about_check_and_setting(gctx, qtbot, window, monkeypatch):
    monkeypatch.setattr("app.workers.launcher.ensure_worker_running", lambda client: False)
    win = window()
    win.show()
    win.go("about")
    about = win.pages["about"]
    about.check_button.click()
    assert sent(gctx, "check_updates") == [{}]
    publish(gctx, update_check_error="Could not reach GitHub")
    win.refresh()
    assert about.update_line.text() == "Updates: could not check (Could not reach GitHub)"
    assert win.pages["settings"].w["check_for_updates"].text() == "Check for updates automatically"


INSTALLING = {"stage": "installing", "done": 0, "total": 0}
NEWER = {"version": "99.0.0", "stop_backup": False}


def test_window_closes_when_installing(gctx, qtbot, window):
    win = window()
    win.show()
    publish(gctx, update_pending=NEWER, update_progress=INSTALLING)
    win.refresh()
    assert not win.isVisible()


def test_reopened_window_survives_old_installing_state(gctx, qtbot, window, monkeypatch):
    """Setup reopens the app before the new worker clears the old state: the window stays,
    keeps refreshing, and closing it does not stop the worker that finishes up."""
    from app import __version__
    publish(gctx, update_pending={"version": __version__, "stop_backup": False},
            update_progress=INSTALLING)
    win = window()
    win.show()
    win.refresh()
    assert win.isVisible() and win.timer.isActive()
    publish(gctx, update_pending=NEWER)               # even a newer one seen from the start
    win.refresh()
    assert win.isVisible()
    gctx.settings_service.update(minimize_to_tray=False)
    win.close()
    assert sent(gctx, "shutdown") == []


def test_cancel_hidden_once_downloaded_and_https_only_links(gctx, qtbot, window, monkeypatch):
    win = window()
    b = home(win)
    publish(gctx, update_available=OFFER, update_pending=NEWER,
            update_progress={"stage": "verifying", "done": 0, "total": 0})
    b.refresh(win.client.state())
    assert b.text.text() == "Updating to 99.0.0: checking the download"
    assert not b.cancel.isVisible()
    opened = []
    monkeypatch.setattr(update_banner.QDesktopServices, "openUrl", lambda url: opened.append(url))
    update_banner._open_https(update_banner.QUrl("file:///C:/Windows/notepad.exe"))
    update_banner._open_https(update_banner.QUrl("https://example.org/notes"))
    assert [u.toString() for u in opened] == ["https://example.org/notes"]
    publish(gctx, update_pending=None, update_progress=None,
            update_available={**OFFER, "installable": False, "page_url": "file:///C:/x"})
    b.refresh(win.client.state())
    b.download.click()
    assert opened[-1].toString() == "https://github.com/ra997mi/iPhotoVault/releases/"


def test_about_still_offers_an_update_that_home_hides(gctx, qtbot, window):
    """"Not now" hides the offer on Home. Somebody who opens About, or asks there for updates,
    must see it."""
    publish(gctx, update_available=OFFER)
    win = window()
    win.window_settings.remove(update_banner.DISMISSED_KEY)
    b = home(win)
    b.not_now.click()
    assert not b.isVisible()
    win.go("about")
    about = win.pages["about"].update_banner
    win.pages["about"].refresh(win.client.state())
    assert about.isVisible() and "1.2.0 is available" in about.text.text()
    assert about.update_now.isVisible() and not about.not_now.isVisible()
    win.window_settings.remove(update_banner.DISMISSED_KEY)
