"""Custom widgets: avatars, progress ring, recent strip, splash, drawn arrows and icons."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from tests.test_gui import family, gctx, window  # noqa: E402,F401  (shared fixtures)


def test_initials_and_colour_are_stable():
    from app.gui.modern import avatar_color, initials
    assert initials("Sara Ahmed") == "SA"
    assert initials("dad") == "D"
    assert initials("") == "?"
    assert initials("me@example.com") == "M"
    assert avatar_color("sara@example.com") == avatar_color("SARA@example.com")
    assert avatar_color("a@x.com").startswith("#")


def test_progress_ring_clamps_and_states(qtbot):
    from app.gui.modern import ProgressRing
    ring = ProgressRing()
    qtbot.addWidget(ring)
    ring.set_state("busy", 140)
    assert ring.value == 100
    ring.set_state("busy", -5)
    assert ring.value == 0
    ring.set_state("busy", None)          # unknown total: spinning ring, no number
    assert ring.value is None
    for state in ("ok", "attention", "idle"):
        ring.set_state(state)
        assert ring.state == state
        ring.grab()                       # paints without error


def test_recent_strip_scoped_and_capped(gctx, family, qtbot, window):
    win = window()
    win.show()
    strip = win.pages["dashboard"].recent
    qtbot.waitUntil(lambda: strip.count() == 8, timeout=3000)     # 13 items, capped at 8
    win.select_account(family)
    qtbot.waitUntil(lambda: strip.count() == 2, timeout=3000)     # Sara's two photos only


def test_recent_strip_hidden_without_media(tmp_path, memory_store, qtbot):
    from app.gui.main_window import MainWindow
    from app.paths import AppPaths
    from app.services.app_context import bootstrap
    ctx = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    win = MainWindow(ctx)
    try:
        assert win.pages["dashboard"].recent.count() == 0
        assert win.pages["dashboard"].recent_box.isHidden()
    finally:
        from PySide6.QtWidgets import QApplication
        win.close()
        win.deleteLater()
        QApplication.processEvents()
        ctx.close()


def test_no_splash_on_offscreen(monkeypatch):
    from app.gui.modern import should_show_splash
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert should_show_splash() is False
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    assert should_show_splash() is True


def test_splash_shows_name_and_version(qtbot):
    from app import DISPLAY_NAME, __version__
    from app.gui.modern import make_splash
    splash = make_splash()
    assert splash.property("title") == DISPLAY_NAME
    assert __version__ in splash.property("subtitle")
    splash.close()


def test_dropdown_and_spin_arrows_are_drawn(qtbot):
    import re
    from pathlib import Path
    from app.gui import theme
    for pal in (theme.LIGHT, theme.DARK):
        css = theme.stylesheet(pal)
        for sub in ("QComboBox::down-arrow", "QDateEdit::down-arrow", "QSpinBox::up-arrow",
                    "QSpinBox::down-arrow"):
            assert sub in css
        images = re.findall(r'image:\s*url\("?([^")]+)"?\)', css)
        assert len(images) >= 3
        assert all(Path(i).is_file() for i in images)


def test_icons_on_windows_10(monkeypatch):
    """Windows 10 has no Segoe Fluent Icons; its Segoe MDL2 Assets uses the same symbols."""
    from app.gui import theme
    monkeypatch.setattr(theme.QFontDatabase, "families", staticmethod(lambda: ["Segoe UI", "Segoe MDL2 Assets"]))
    assert theme.icon_font() == "Segoe MDL2 Assets"
    assert theme.has_icon_font()
    monkeypatch.setattr(theme.QFontDatabase, "families", staticmethod(lambda: ["Segoe UI", "Segoe Fluent Icons", "Segoe MDL2 Assets"]))
    assert theme.icon_font() == "Segoe Fluent Icons"
    monkeypatch.setattr(theme.QFontDatabase, "families", staticmethod(lambda: ["DejaVu Sans"]))
    assert theme.icon_font() is None and not theme.has_icon_font()


def test_installer_allows_windows_10():
    from pathlib import Path
    iss = (Path(__file__).resolve().parents[1] / "installer" / "PhotoVault.iss").read_text(encoding="utf-8")
    assert "MinVersion=10.0.17763" in iss            # Windows 10 1809, Qt 6's minimum
    assert '#define AppName "iPhotoVault"' in iss


def test_splash_is_sharp_on_scaled_screens(qapp):
    from app.gui.modern import make_splash
    splash = make_splash(dpr=2.0)
    pm = splash.pixmap()
    assert pm.devicePixelRatio() == 2.0
    assert (pm.width(), pm.height()) == (920, 520)       # 460 x 260 logical, twice the pixels
