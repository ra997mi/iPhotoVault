"""Uninstall (remove-app-data, the uninstaller question) and Copy diagnostics."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_gui import gctx, window  # noqa: F401


# ------------------------------------------------------------------ uninstall: remove app data
def test_remove_app_data_forgets_and_deletes_only_our_files(gctx):
    from app.services.maintenance import remove_app_data
    root = gctx.paths.root
    backup = Path(gctx.settings.backup_folder)
    photos_before = sorted(p.name for p in backup.rglob("*.JPG"))
    (root / "Thumbnails").mkdir(exist_ok=True)
    (root / "window.ini").write_text("[x]")
    (root / "my notes.txt").write_text("not ours")              # something the app did not make
    removed = remove_app_data(gctx)                             # closes the context
    for name in ("Database", "Logs", "Session", "Secrets", "Temp", "Thumbnails", "window.ini"):
        assert not (root / name).exists(), name
    assert "Database" in removed and "window.ini" in removed
    assert (root / "my notes.txt").read_text() == "not ours"    # kept, so the folder stays
    assert sorted(p.name for p in backup.rglob("*.JPG")) == photos_before   # backup untouched


def test_remove_app_data_removes_the_empty_folder(tmp_path, memory_store):
    from app.paths import AppPaths
    from app.services.app_context import bootstrap
    from app.services.maintenance import remove_app_data
    ctx = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    remove_app_data(ctx)
    assert not (tmp_path / "pv").exists()


def test_cli_has_remove_app_data():
    from app.main import build_parser
    assert build_parser().parse_args(["--remove-app-data"]).remove_app_data


def test_last_uninstall_steps_do_not_create_the_data_folder_again(tmp_path, monkeypatch):
    """After "Yes", the uninstaller still stops the worker and removes the startup task."""
    from app.main import main
    from app.scheduler import windows_task
    calls = []
    monkeypatch.setattr(windows_task, "apply_setting", lambda on: calls.append(on) or (True, "ok"))
    root = tmp_path / "pv"
    assert main(["--data-dir", str(root), "--stop-worker"]) == 0
    assert main(["--data-dir", str(root), "--unregister-startup"]) == 0
    assert calls == [False]                                     # the task is still removed
    assert not root.exists()


def test_uninstaller_asks_and_keeps_by_default():
    iss = (Path(__file__).resolve().parents[1] / "installer" / "PhotoVault.iss").read_text("utf-8")
    assert "--remove-app-data" in iss
    assert "MB_DEFBUTTON2" in iss and "UninstallSilent" in iss      # No is the default; silent keeps


# ------------------------------------------------------------------ Copy diagnostics
def test_diagnostics_hide_personal_details(gctx):
    from app.services.diagnostics import diagnostics
    text = diagnostics(gctx)
    data = json.loads(text)
    assert data["version"] and "windows" in data
    assert "me@example.com" not in text and "m***@example.com" in text
    assert str(Path.home()) not in text and "password" not in text.replace("password_saved", "")


def test_about_page_copies_diagnostics(gctx, qtbot, window):
    from PySide6.QtWidgets import QApplication
    win = window()
    win.go("about")
    win.pages["about"].diagnostics_button.click()
    text = QApplication.clipboard().text()
    assert json.loads(text)["version"]
    assert "copied" in win.statusBar().currentMessage().lower()


@pytest.mark.parametrize("raw, masked", [
    ("sara.b@icloud.com", "s***@icloud.com"),
    ("x@y.org", "x***@y.org"),
])
def test_mask_email(raw, masked):
    from app.services.diagnostics import anonymize
    assert anonymize(f"id {raw}.") == f"id {masked}."
