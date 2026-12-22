"""GUI smoke tests (offscreen). They build the real window against a simulated iCloud."""

import os
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402

from app.paths import AppPaths  # noqa: E402
from app.services.app_context import bootstrap  # noqa: E402
from app.services.sync_engine import SyncEngine, SyncMode  # noqa: E402

SHOTS = Path(os.environ.get("PHOTOVAULT_SCREENSHOTS", "")) if os.environ.get("PHOTOVAULT_SCREENSHOTS") else None


def make_jpeg(path: Path, color, date: str) -> None:
    from PIL import Image, ImageDraw
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (640, 480), color)
    d = ImageDraw.Draw(im)
    d.ellipse((220, 120, 420, 320), fill=(255, 255, 255))
    exif = im.getexif()
    exif[271], exif[272] = "Apple", "iPhone 15 Pro"
    im.save(path, "JPEG", exif=exif)
    ts = time.mktime(time.strptime(date, "%Y-%m-%d"))
    os.utime(path, (ts, ts))


@pytest.fixture
def gctx(tmp_path, memory_store, fake_cloud):
    ctx = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    backup = tmp_path / "Backup"
    ctx.settings_service.update(apple_id="me@example.com", backup_folder=str(backup),
                                storage_warning_min_gb=0, storage_warning_percent=1)
    colors = [(52, 120, 246), (255, 149, 0), (52, 199, 89), (175, 82, 222), (255, 59, 48), (90, 200, 250)]
    for i, c in enumerate(colors * 2):
        make_jpeg(backup / "Photos" / "2025" / f"2025-0{i % 9 + 1}" / f"IMG_{i:04}.JPG", c,
                  f"2025-0{i % 9 + 1}-1{i % 9}")
    fake_cloud.add("IMG_9000.MOV", "2025-07-01T00:00:00", type="video", size=4000)
    SyncEngine(ctx, engine=fake_cloud.engine).run(SyncMode.FULL)
    acc = ctx.accounts.get_by_identifier("me@example.com")
    ctx.accounts.set_auth_status(acc["id"], "authenticated")
    yield ctx
    ctx.close()


@pytest.fixture
def window(gctx, qtbot):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from app.gui.main_window import MainWindow
    holder = []

    def make():
        win = MainWindow(gctx)
        win.resize(1280, 820)
        holder.append(win)
        return win

    yield make
    for win in holder:          # close before the database goes away
        win.close()
        win.deleteLater()
    QApplication.processEvents()
    # processEvents() leaves deleteLater() undone; every window left over slows the next tests
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def shot(widget, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        widget.grab().save(str(SHOTS / f"{name}.png"))


def test_every_page_renders(gctx, qtbot, window):
    from app.gui.main_window import PAGE_KEYS
    from app.workers.ipc import WorkerChannel
    WorkerChannel(gctx.db).publish(status="idle", message="Backup complete.", paused=False,
                                   heartbeat={"pid": 1, "at": __import__("app.database.connection", fromlist=["x"]).utc_now()},
                                   next_run_at="2030-01-01T00:00:00+00:00",
                                   last_result={"outcome": "success", "message": "Backup complete.",
                                                "failed": 0, "downloaded": 13})
    win = window()
    win.resize(1280, 820)
    win.show()
    for key in PAGE_KEYS:
        win.go(key)
        qtbot.wait(150)
        assert win.current_page() is win.pages[key]
        shot(win, key)
    win.go("photos")
    browser = win.pages["photos"].browser
    qtbot.waitUntil(lambda: browser.model.count() == 12, timeout=5000)
    qtbot.wait(1500)    # thumbnails generated in the background
    browser.view.setCurrentIndex(browser.model.index_of(0))
    qtbot.wait(200)
    assert browser.f_name.text().startswith("IMG_")
    assert "640 × 480" == browser.f_res.text()
    shot(win, "photos_selected")
    win.go("videos")
    qtbot.waitUntil(lambda: win.pages["videos"].browser.model.count() == 1, timeout=5000)
    # dashboard numbers; a fresh heartbeat, as the walk above can take longer than
    # HEARTBEAT_STALE_S on a busy machine and the worker would then count as stopped
    WorkerChannel(gctx.db).publish(heartbeat={"pid": 1, "at": __import__(
        "app.database.connection", fromlist=["x"]).utc_now()})
    win.go("dashboard")
    dash = win.pages["dashboard"]
    assert dash.c_photos.value.text() == "12"
    assert dash.c_videos.value.text() == "1"
    assert dash.headline.text() == "Your photos are backed up"


def test_dark_theme(gctx, qtbot, window):
    gctx.settings_service.update(theme="dark")
    win = window()
    win.show()
    assert win.palette_.name == "dark"
    qtbot.wait(100)
    shot(win, "dashboard_dark")


def test_sign_in_flow_in_gui(gctx, fake_cloud, qtbot, window):
    from app.icloud.auth import AuthState
    fake_cloud.set(auth="2fa")
    win = window()
    win.show()
    win.go("account")
    page = win.pages["account"]
    page.password.setText("my-password")
    page.b_sign_in.click()
    qtbot.waitUntil(lambda: page.code_card.isVisible(), timeout=20000)
    assert "verification code" in page.code_hint.text()
    shot(win, "account_code")
    page.code.setText("123456")
    page.b_verify.click()
    qtbot.waitUntil(lambda: page.auth.status.state == AuthState.SIGNED_IN, timeout=20000)
    qtbot.waitUntil(lambda: page.state_label.text() == "Signed in", timeout=5000)
    acc = gctx.accounts.get_by_identifier("me@example.com")
    assert acc["auth_status"] == "authenticated"
    assert gctx.db.query_one("SELECT command FROM worker_commands ORDER BY id DESC LIMIT 1")[0] == "auth_changed"


def test_check_connection_locks_sign_in_until_it_answers(gctx, fake_cloud, qtbot, window):
    # Each check is a sign-in to Apple; starting more while one runs got Apple to
    # refuse sign-ins altogether (log of 2026-12-19).
    fake_cloud.set(auth="throttled")
    win = window()
    win.show()
    win.go("account")
    page = win.pages["account"]
    page.b_check.click()
    assert not page.b_check.isEnabled() and not page.b_sign_in.isEnabled()
    qtbot.waitUntil(lambda: "few hours" in page.message.text(), timeout=20000)
    assert page.b_check.isEnabled()


def test_settings_validation_and_save(gctx, qtbot, window):
    win = window()
    win.go("settings")
    page = win.pages["settings"]
    page.w["sync_interval_minutes"].setValue(45)
    page.w["theme"].setCurrentIndex(page.w["theme"].findData("dark"))
    assert page.save()
    assert gctx.settings.sync_interval_minutes == 45 and gctx.settings.theme == "dark"


def test_storage_page_duplicates(gctx, qtbot, window):
    win = window()
    win.show()
    win.go("storage")
    page = win.pages["storage"]
    assert page.dups.rowCount() == 6     # test photos use 6 colours twice: real duplicates
    assert "free of" in page.space_text.text()


def test_devices_scan(gctx, qtbot):
    from app.services.devices import scan_camera_models
    assert scan_camera_models(gctx) == {"Apple iPhone 15 Pro": 12}
    rows = gctx.db.query_all("SELECT device_name FROM devices")
    assert [r[0] for r in rows] == ["Apple iPhone 15 Pro"]


def test_albums_page_has_hidden_entry(gctx, qtbot, window):
    backup = Path(gctx.settings.backup_folder)
    for i in range(2):
        make_jpeg(backup / "Hidden" / "Photos" / "2025" / "2025-08" / f"IMG_H{i}.JPG",
                  (20, 20, 20 + i), "2025-08-0" + str(i + 1))
    SyncEngine(gctx, engine=None).run(SyncMode.VERIFY)   # index what is on disk, no download
    win = window()
    win.show()
    win.go("albums")
    page = win.pages["albums"]
    qtbot.waitUntil(lambda: page.list.count() > 0, timeout=5000)
    first = page.list.item(0)
    assert first.text().startswith("Hidden") and "(2)" in first.text()
    page.list.setCurrentItem(first)
    browser = page.browser
    qtbot.waitUntil(lambda: browser.model.count() == 2, timeout=5000)
    browser.view.setCurrentIndex(browser.model.index_of(0))
    qtbot.wait(200)
    assert browser.f_hidden.text() == "Yes"
    win.go("photos")
    photos = win.pages["photos"].browser
    qtbot.waitUntil(lambda: photos.model.count() == 14, timeout=5000)
    photos.view.setCurrentIndex(photos.model.index_of(0))
    qtbot.wait(200)
    assert photos.f_hidden.text() in ("Yes", "No")


def add_and_index(gctx, rel_dir: str, name: str, color) -> None:
    backup = Path(gctx.settings.backup_folder)
    make_jpeg(backup / rel_dir / name, color, "2025-12-01")
    SyncEngine(gctx, engine=None).run(SyncMode.VERIFY)   # index what is on disk, no download


@pytest.fixture
def instant_refresh(monkeypatch):
    from app.gui.pages import media as media_page
    monkeypatch.setattr(media_page, "REFRESH_SECONDS", 0)


def test_photos_page_shows_new_items_without_switching(gctx, qtbot, window, instant_refresh):
    win = window()
    win.show()
    win.go("photos")
    browser = win.pages["photos"].browser
    qtbot.waitUntil(lambda: browser.model.count() == 12, timeout=5000)
    add_and_index(gctx, "Photos/2025/2025-12", "IMG_NEW1.JPG", (1, 2, 3))
    win.refresh()
    qtbot.waitUntil(lambda: browser.model.count() == 13, timeout=5000)


def test_page_refresh_keeps_selection_and_scroll(gctx, qtbot, window, instant_refresh):
    win = window()
    win.show()
    win.go("photos")
    browser = win.pages["photos"].browser
    qtbot.waitUntil(lambda: browser.model.count() == 12, timeout=5000)
    browser.view.setCurrentIndex(browser.model.index_of(5))
    chosen = browser.view.currentIndex().data(Qt.ItemDataRole.UserRole)["id"]
    bar = browser.view.verticalScrollBar()
    scroll = bar.value()
    add_and_index(gctx, "Photos/2025/2025-12", "IMG_NEW2.JPG", (4, 5, 6))
    win.refresh()
    qtbot.waitUntil(lambda: browser.model.count() == 13, timeout=5000)
    assert browser.view.currentIndex().data(Qt.ItemDataRole.UserRole)["id"] == chosen
    assert bar.value() == scroll


def test_albums_hidden_count_updates(gctx, qtbot, window, instant_refresh):
    win = window()
    win.show()
    win.go("albums")
    page = win.pages["albums"]
    qtbot.wait(200)
    assert not page.list.item(0).text().startswith("Hidden")
    add_and_index(gctx, "Hidden/Photos/2025/2025-12", "IMG_H9.JPG", (7, 8, 9))
    win.refresh()
    qtbot.waitUntil(lambda: page.list.item(0).text().startswith("Hidden"), timeout=5000)


def test_albums_refresh_keeps_hidden_selection(gctx, qtbot, window, instant_refresh):
    for i in range(3):
        add_and_index(gctx, "Hidden/Photos/2025/2025-11", f"IMG_K{i}.JPG", (30, 30, 30 + i))
    win = window()
    win.show()
    win.go("albums")
    page = win.pages["albums"]
    qtbot.waitUntil(lambda: page.list.count() > 0, timeout=5000)
    page.list.setCurrentItem(page.list.item(0))
    browser = page.browser
    qtbot.waitUntil(lambda: browser.model.count() == 3, timeout=5000)
    browser.view.setCurrentIndex(browser.model.index_of(2))
    chosen = browser.view.currentIndex().data(Qt.ItemDataRole.UserRole)["id"]
    add_and_index(gctx, "Hidden/Photos/2025/2025-11", "IMG_K9.JPG", (9, 9, 9))
    win.refresh()
    qtbot.waitUntil(lambda: browser.model.count() == 4, timeout=5000)
    assert page.list.currentItem().text().startswith("Hidden")
    assert browser.hidden is True
    assert browser.view.currentIndex().data(Qt.ItemDataRole.UserRole)["id"] == chosen


# ---------------------------------------------------------------- several accounts
@pytest.fixture
def family(gctx, tmp_path):
    """A second account, Sara, with her own folder holding 2 photos. Returns her id."""
    from app.services.account_service import AccountService
    from app.services.app_context import adopt_current_account
    adopt_current_account(gctx)
    sara_folder = tmp_path / "SaraBackup"
    b = AccountService(gctx.accounts, gctx.apple_password_store, ctx=gctx).add_account(
        "sara@example.com", "Sara", str(sara_folder))
    for i in range(2):
        make_jpeg(sara_folder / "Photos" / "2025" / "2025-05" / f"SARA_{i}.JPG", (10, 20, 30 + i),
                  "2025-05-0" + str(i + 1))
    SyncEngine(gctx.for_account(b), engine=None).run(SyncMode.VERIFY)
    return b


def account_names(win) -> list[str]:
    """The account card's menu: one entry per account, then "Add account…" and the rest."""
    texts = [a.text() for a in win.account_card.menu().actions() if not a.isSeparator()]
    return texts[:texts.index("Add account…") + 1]


def test_switching_account_changes_photos(gctx, family, qtbot, window):
    win = window()
    win.show()
    win.go("photos")
    browser = win.pages["photos"].browser
    qtbot.waitUntil(lambda: browser.model.count() == 12, timeout=5000)
    win.select_account(family)
    qtbot.waitUntil(lambda: browser.model.count() == 2, timeout=5000)
    assert win.ctx.account_id == family
    assert gctx.settings.selected_account_id == family
    names = account_names(win)
    assert "Sara (sara@example.com)" in names and names[-1] == "Add account…"


def test_dashboard_lists_accounts(gctx, family, qtbot, window):
    from app.workers.ipc import WorkerChannel
    me = gctx.accounts.get_by_identifier("me@example.com")["id"]
    WorkerChannel(gctx.db).publish(status="idle", accounts=[
        {"id": me, "name": "me@example.com", "apple_id": "me@example.com", "status": "idle",
         "message": "", "last_result": {"finished_at": "2026-12-18T10:00:00+00:00"}, "queued": False},
        {"id": family, "name": "Sara", "apple_id": "sara@example.com", "status": "idle",
         "message": "", "last_result": None, "queued": True}])
    win = window()
    win.show()
    win.go("dashboard")
    dash = win.pages["dashboard"]
    assert dash.accounts_table.rowCount() == 2
    assert dash.accounts_table.item(1, 0).text() == "Sara"
    assert "aiting" in dash.accounts_table.item(1, 2).text()


def test_back_up_now_names_selected_account(gctx, family, qtbot, window):
    import json
    gctx.accounts.set_auth_status(family, "authenticated")
    win = window()
    win.select_account(family)
    win.client.is_alive = lambda: True   # no worker runs in tests
    page = win.pages["dashboard"]
    page.refresh({"status": "idle"})
    page.main_action.click()
    row = gctx.db.query_one("SELECT command, payload FROM worker_commands ORDER BY id DESC LIMIT 1")
    assert row[0] == "full_scan" and json.loads(row[1]) == {"account_id": family}   # her first backup


def test_remove_account_from_account_page(gctx, family, qtbot, window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    sara_folder = Path(gctx.accounts.get(family)["backup_folder"])
    win = window()
    win.select_account(family)
    win.go("account")
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.Yes)
    win.pages["account"].b_remove.click()
    assert asked and str(sara_folder) in asked[0][2]
    names = account_names(win)
    assert not any("sara@example.com" in n for n in names)
    assert sara_folder.is_dir() and len(list(sara_folder.rglob("*.JPG"))) == 2
    assert win.ctx.account_id == gctx.accounts.get_by_identifier("me@example.com")["id"]


def test_code_prompt_names_the_person(gctx, family, fake_cloud, qtbot, window):
    fake_cloud.set(auth="2fa")
    win = window()
    win.show()
    win.select_account(family)
    win.go("account")
    page = win.pages["account"]
    assert page.apple_id.text() == "sara@example.com"
    page.password.setText("pw")
    page.b_sign_in.click()
    qtbot.waitUntil(lambda: page.code_card.isVisible(), timeout=20000)
    assert "The code was sent to Sara's Apple devices." in page.code_hint.text()
    page.auth.cancel()
    # let the cancelled sign-in finish and its last status reach the page before teardown
    qtbot.waitUntil(lambda: not page.auth.busy and not page.code_card.isVisible(), timeout=20000)
    qtbot.wait(100)


def test_relocation_refuses_other_accounts_folder(gctx, family):
    from app.services.relocation import RelocationError, relocate
    sara_folder = gctx.accounts.get(family)["backup_folder"]
    me = gctx.accounts.get_by_identifier("me@example.com")["id"]
    with pytest.raises(RelocationError, match="Sara"):
        relocate(gctx.for_account(me), str(Path(sara_folder) / "Dad"), copy_existing=False)


def test_first_account_region_change_reaches_sign_in(tmp_path, memory_store, qtbot):
    """Fresh install: the sign-in service made before the account existed must read the
    account's own settings once it is set up."""
    from PySide6.QtWidgets import QApplication
    from app.gui.main_window import MainWindow
    ctx = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    win = MainWindow(ctx)
    try:
        page = win.pages["account"]
        assert win.ctx.account_id is None and page.auth is not None   # first-account mode
        ctx.settings_service.update(apple_id="me@example.com", backup_folder=str(tmp_path / "B"))
        win.refresh()                                   # adopts the first account
        assert win.ctx.account_id is not None
        page.region.setCurrentIndex(page.region.findData("cn"))
        page.b_save.click()
        assert ctx.settings.icloud_domain == "com"      # the global value is not the account's
        assert page.auth.settings_provider().icloud_domain == "cn"
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()
        ctx.close()


def test_sign_in_sends_accounts_changed_when_enabled_toggled(gctx, family, fake_cloud, qtbot,
                                                             window):
    fake_cloud.set(auth="2fa")
    win = window()
    win.show()
    win.select_account(family)
    win.go("account")
    page = win.pages["account"]
    page.enabled.setChecked(False)
    page.name.setText("Sara B")
    page.password.setText("pw")
    page.b_sign_in.click()
    commands = [r[0] for r in gctx.db.query_all("SELECT command FROM worker_commands")]
    assert "accounts_changed" in commands
    assert "Sara B (sara@example.com)" in account_names(win)
    from app.icloud.auth import AuthState
    qtbot.waitUntil(lambda: page.auth.status.state == AuthState.NEEDS_CODE, timeout=20000)
    page.auth.cancel()
    qtbot.waitUntil(lambda: not page.auth.busy and not page.code_card.isVisible(), timeout=20000)
    qtbot.wait(100)


def test_change_folder_default_is_not_d_drive(tmp_path, memory_store, qtbot):
    from PySide6.QtWidgets import QApplication
    from app.gui.main_window import MainWindow
    from app.gui.pages.storage import ChangeFolderDialog
    ctx = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    win = MainWindow(ctx)
    try:
        dlg = ChangeFolderDialog(win)
        assert not dlg.path.text().upper().startswith("D:")
        dlg.deleteLater()
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()
        ctx.close()


def test_start_page_follows_configured_accounts(tmp_path, memory_store, qtbot):
    """After the account from the old single-account settings is removed, the window must
    still open on the Dashboard while another account is set up."""
    from PySide6.QtWidgets import QApplication
    from app.gui.main_window import MainWindow
    from app.services.account_service import AccountService
    ctx = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    wins = []
    try:
        wins.append(MainWindow(ctx))
        assert wins[-1].current_page() is wins[-1].pages["dashboard"]   # first run too
        AccountService(ctx.accounts, memory_store, ctx.paths, ctx=ctx).add_account(
            "sara@example.com", "Sara", str(tmp_path / "Sara"))
        assert not ctx.settings.apple_id                 # global settings name no account
        wins.append(MainWindow(ctx))
        assert wins[-1].current_page() is wins[-1].pages["dashboard"]
    finally:
        for win in wins:
            win.close()
            win.deleteLater()
        QApplication.processEvents()
        ctx.close()


def test_devices_page_shows_only_this_account(gctx, family, qtbot, window):
    me = gctx.accounts.get_by_identifier("me@example.com")["id"]
    gctx.db.execute("INSERT INTO devices (device_name, last_seen, account_id) VALUES (?,?,?)",
                    ("iPhone 15", "2025-01-01T00:00:00", me))
    gctx.db.execute("INSERT INTO devices (device_name, last_seen, account_id) VALUES (?,?,?)",
                    ("iPhone 12", "2025-01-01T00:00:00", family))
    win = window()
    win.select_account(family)
    page = win.pages["devices"]
    page.load()
    names = [page.devices.item(i, 0).text() for i in range(page.devices.rowCount())]
    assert names == ["iPhone 12"]


def test_signed_in_hides_the_sign_in_form(gctx, qtbot, window):
    from app.icloud.auth import AuthState
    win = window()
    win.show()
    win.go("account")
    page = win.pages["account"]
    page.auth._force(AuthState.SIGNED_IN, "")
    qtbot.waitUntil(lambda: not page.b_sign_in.isVisibleTo(page), timeout=3000)
    assert not page.password.isVisibleTo(page)
    assert page.b_sign_out.isVisibleTo(page)
    page.auth._force(AuthState.EXPIRED, "")
    qtbot.waitUntil(lambda: page.b_sign_in.isVisibleTo(page), timeout=3000)
    assert page.password.isVisibleTo(page)


def test_password_eye_shows_and_hides_the_typing(gctx, qtbot, window):
    from PySide6.QtWidgets import QLineEdit
    win = window()
    win.show()
    win.go("account")
    page = win.pages["account"]
    assert page.password.echoMode() == QLineEdit.EchoMode.Password
    page.password.setText("secret")
    page.show_password.trigger()
    assert page.password.echoMode() == QLineEdit.EchoMode.Normal
    from app.icloud.auth import AuthState
    page.auth._force(AuthState.SIGNED_OUT, "")
    qtbot.waitUntil(lambda: page.password.isVisibleTo(page), timeout=3000)
    shot(page.password, "account-eye")
    page.show_password.trigger()
    assert page.password.echoMode() == QLineEdit.EchoMode.Password
