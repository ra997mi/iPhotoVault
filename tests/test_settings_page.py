"""Settings page: switches, readable units, Basic with a folded Advanced part."""

from __future__ import annotations

import json

from PySide6.QtWidgets import QCheckBox, QGroupBox

from tests.test_gui import family, gctx, window  # noqa: F401

BASIC = ("auto_sync", "sync_interval_minutes", "folder_structure", "download_live_photos",
         "download_edited_versions", "bandwidth_limit_kbps", "start_with_windows",
         "minimize_to_tray", "theme", "notifications_enabled")
ADVANCED = ("file_naming", "connection_timeout_s", "download_timeout_s", "max_retries",
            "retry_base_delay_s", "incremental_until_found", "verify_library_days", "log_level",
            "storage_warning_percent")


def test_human_duration():
    from app.gui.settings_widgets import human_duration
    assert human_duration(30) == "30 s"
    assert human_duration(60) == "1 min"
    assert human_duration(90) == "1 min 30 s"
    assert human_duration(3600) == "1 hour"
    assert human_duration(5400) == "1 h 30 min"
    assert human_duration(7200) == "2 hours"


def settings_page(window):
    win = window()
    win.show()
    win.go("settings")
    return win, win.pages["settings"]


def test_switches_replace_checkboxes(gctx, qtbot, window):
    from app.gui.settings_widgets import Toggle
    _, page = settings_page(window)
    boxes = [w for w in page.w.values() if isinstance(w, QCheckBox)]
    assert boxes and all(isinstance(w, Toggle) for w in boxes)
    t = page.w["auto_sync"]
    was = t.isChecked()
    t.click()
    assert t.isChecked() != was
    t.grab()                                   # paints without error


def test_times_are_readable(gctx, qtbot, window):
    _, page = settings_page(window)
    assert page.w["download_timeout_s"].currentText() == "1 hour"      # default 3600 s
    assert page.w["sync_interval_minutes"].currentText() == "30 min"
    assert page.w["connection_timeout_s"].currentText() == "30 s"
    assert page.w["verify_library_days"].currentText() == "Every week"
    assert page.w["bandwidth_limit_kbps"].currentText() == "Unlimited"
    page.w["sync_interval_minutes"].setValue(95)                        # not a preset
    assert page.w["sync_interval_minutes"].value() == 95
    assert page.w["sync_interval_minutes"].currentText() == "1 h 35 min"


def test_preset_value_is_saved(gctx, qtbot, window):
    _, page = settings_page(window)
    page.w["download_timeout_s"].setValue(7200)
    assert page.w["download_timeout_s"].currentText() == "2 hours"
    assert page.save()
    assert gctx.settings_service.load().download_timeout_s == 7200


def test_advanced_is_folded(gctx, qtbot, window):
    _, page = settings_page(window)
    assert not page.findChildren(QGroupBox)            # headings, not titles on the border
    assert not page.advanced.isVisible()
    for key in BASIC:
        assert page.w[key].isVisible(), key
    for key in ADVANCED:
        assert page.advanced.isAncestorOf(page.w[key]), key
    page.advanced_button.click()
    assert page.advanced.isVisible() and page.w["max_retries"].isVisible()


def test_notification_choices_follow_the_main_switch(gctx, qtbot, window):
    _, page = settings_page(window)
    page.w["notifications_enabled"].setChecked(False)
    assert not page.w["notify_problems"].isEnabled()
    page.w["notifications_enabled"].setChecked(True)
    assert page.w["notify_problems"].isEnabled()


def test_export_leaves_out_per_account_fields(gctx, tmp_path):
    from app.config import ACCOUNT_FIELDS
    out = tmp_path / "settings.json"
    gctx.settings_service.export_json(out, omit=ACCOUNT_FIELDS)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert not set(ACCOUNT_FIELDS) & set(data)
    assert "sync_interval_minutes" in data


def test_switching_account_keeps_unsaved_settings(gctx, family, qtbot, window):
    win = window()
    page = win.pages["settings"]
    page.w["sync_interval_minutes"].setValue(95)
    win.select_account(family)
    assert page.w["sync_interval_minutes"].value() == 95
