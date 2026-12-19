"""First-run setup wizard (also used for "Add account")."""

import json

import pytest

pytest.importorskip("PySide6")

from app.paths import AppPaths  # noqa: E402
from app.services.app_context import bootstrap  # noqa: E402
from tests.test_gui import gctx, window  # noqa: E402,F401

GB = 1024 ** 3


@pytest.fixture
def fresh(tmp_path, memory_store, fake_cloud, qtbot):
    """A first start: no account at all."""
    from PySide6.QtWidgets import QApplication
    from app.gui.main_window import MainWindow
    ctx = bootstrap(AppPaths(tmp_path / "fresh"), credentials=memory_store, console_logging=False)
    wins = []

    def make():
        win = MainWindow(ctx)
        win.resize(1280, 820)
        wins.append(win)
        return win
    yield ctx, make
    for win in wins:
        win.close()
        win.deleteLater()
    QApplication.processEvents()
    ctx.close()


def commands(ctx):
    return [(r["command"], json.loads(r["payload"]) if r["payload"] else None)
            for r in ctx.db.query_all("SELECT command, payload FROM worker_commands ORDER BY id")]


def test_suggested_folder_is_on_the_drive_with_most_space():
    from app.services.account_service import suggest_backup_folder
    drives = {"C:\\": 50 * GB, "E:\\": 380 * GB}
    assert suggest_backup_folder("Sara", drives) == "E:\\iPhotoVault\\Sara"
    assert suggest_backup_folder("", drives) == "E:\\iPhotoVault\\Backup"
    assert suggest_backup_folder("a/b:c", {"C:\\": GB}) == "C:\\iPhotoVault\\a_b_c"


def test_first_start_opens_the_wizard(fresh, qtbot):
    ctx, make = fresh
    win = make()
    win.show()
    qtbot.waitUntil(lambda: win.setup_wizard is not None and win.setup_wizard.isVisible(),
                    timeout=3000)
    wiz = win.setup_wizard
    assert wiz.steps.currentWidget() is wiz.welcome
    assert not wiz.back_button.isVisible()


def test_wizard_sets_up_signs_in_and_starts_the_first_backup(fresh, qtbot, fake_cloud, tmp_path):
    from tests.test_gui import shot
    fake_cloud.set(auth="2fa")
    ctx, make = fresh
    win = make()
    win.show()
    qtbot.waitUntil(lambda: win.setup_wizard is not None, timeout=3000)
    wiz = win.setup_wizard
    shot(wiz, "wizard_welcome")
    wiz.next_button.click()                                   # welcome -> account
    assert wiz.steps.currentWidget() is wiz.account_step
    wiz.name.setText("Me")
    wiz.apple_id.setText("me@example.com")
    wiz.next_button.click()                                   # account -> folder
    assert wiz.steps.currentWidget() is wiz.folder_step
    assert wiz.folder.text().endswith("\\iPhotoVault\\Me")    # a suggestion is filled in
    assert "free" in wiz.free_space.text()
    wiz.folder.setText(str(tmp_path / "MyBackup"))
    shot(wiz, "wizard_folder")
    wiz.next_button.click()                                   # creates the account
    assert wiz.steps.currentWidget() is wiz.sign_in_step
    row = ctx.accounts.get_by_identifier("me@example.com")
    assert row["backup_folder"] == str(tmp_path / "MyBackup") and row["enabled"] == 0
    assert not wiz.next_button.isEnabled()                    # sign in first (or "later")
    wiz.password.setText("my-password")
    wiz.sign_in_button.click()
    qtbot.waitUntil(lambda: wiz.code_row.isVisible(), timeout=20000)
    shot(wiz, "wizard_code")
    wiz.code.setText("123456")
    wiz.verify_button.click()
    qtbot.waitUntil(lambda: wiz.steps.currentWidget() is wiz.ready_step, timeout=20000)
    assert ctx.accounts.get(row["id"])["auth_status"] == "authenticated"
    assert not wiz.automatic.isChecked()                      # off unless the user ticks it
    wiz.automatic.setChecked(True)
    shot(wiz, "wizard_ready")
    wiz.start_button.click()
    assert not wiz.isVisible()
    assert ctx.accounts.get(row["id"])["enabled"] == 1
    assert ("full_scan", {"account_id": row["id"]}) in commands(ctx)
    assert win.ctx.account_id == row["id"]
    assert win.current_page() is win.pages["dashboard"]


def test_wizard_sign_in_can_wait(fresh, qtbot, tmp_path):
    ctx, make = fresh
    win = make()
    win.show()
    qtbot.waitUntil(lambda: win.setup_wizard is not None, timeout=3000)
    wiz = win.setup_wizard
    wiz.next_button.click()
    wiz.apple_id.setText("me@example.com")
    wiz.next_button.click()
    wiz.folder.setText(str(tmp_path / "B"))
    wiz.next_button.click()
    wiz.later_button.click()
    assert wiz.steps.currentWidget() is wiz.ready_step
    assert not wiz.start_button.isEnabled()                   # no backup before signing in
    assert "sign in" in wiz.ready_text.text().lower()
    wiz.finish_button.click()
    assert win.current_page() is win.pages["account"]


def test_add_account_uses_the_wizard_and_checks_the_folder(gctx, qtbot, window):
    from pathlib import Path
    win = window()
    win.show()
    win._add_account()
    wiz = win.setup_wizard
    assert wiz.steps.currentWidget() is wiz.account_step       # no welcome page this time
    wiz.apple_id.setText("kid@example.com")
    wiz.name.setText("Kid")
    wiz.next_button.click()
    wiz.folder.setText(str(Path(gctx.settings.backup_folder) / "Sub"))
    wiz.next_button.click()
    assert wiz.steps.currentWidget() is wiz.folder_step
    assert "inside" in wiz.error.text()
    assert gctx.accounts.get_by_identifier("kid@example.com") is None


def test_wizard_needs_an_apple_id(fresh, qtbot):
    ctx, make = fresh
    win = make()
    win.show()
    qtbot.waitUntil(lambda: win.setup_wizard is not None, timeout=3000)
    wiz = win.setup_wizard
    wiz.next_button.click()
    wiz.apple_id.setText("not-an-email")
    wiz.next_button.click()
    assert wiz.steps.currentWidget() is wiz.account_step
    assert wiz.error.text()


def test_finishing_an_account_without_folder_keeps_its_sign_in(fresh, tmp_path):
    """An account saved before a folder was chosen keeps its session folder."""
    from app.services.account_service import AccountService
    ctx, _ = fresh
    acc = ctx.accounts.upsert("me@example.com")
    assert ctx.accounts.get(acc)["session_dir"] is None        # uses the main session folder
    svc = AccountService(ctx.accounts, ctx.apple_password_store, ctx.paths, ctx=ctx)
    assert svc.add_account("me@example.com", "Me", str(tmp_path / "B")) == acc
    assert ctx.accounts.get(acc)["session_dir"] is None
