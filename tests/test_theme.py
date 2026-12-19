"""Theme: dark mode on every page, sidebar icons, page fade, title bars."""

from __future__ import annotations

from tests.test_gui import gctx, shot, window  # noqa: F401


def test_every_page_in_dark_mode(gctx, qtbot, window):
    from app.gui.main_window import PAGE_KEYS
    gctx.settings_service.update(theme="dark")
    win = window()
    win.show()
    assert win.palette_.name == "dark"
    for key in PAGE_KEYS:
        win.go(key)
        qtbot.wait(120)
        assert win.current_page() is win.pages[key]
        shot(win, f"dark_{key}")
    win.go("photos")
    b = win.pages["photos"].browser
    qtbot.waitUntil(lambda: b.model.count() == 12, timeout=5000)
    qtbot.wait(800)
    b.view.setCurrentIndex(b.model.index_of(0))
    shot(win, "dark_photos_selected")
    win.go("settings")
    win.pages["settings"].advanced_button.click()
    qtbot.wait(200)
    shot(win, "dark_settings_advanced")


def test_sidebar_icons_light_up_when_selected(gctx, qtbot, window):
    from PySide6.QtGui import QIcon
    from app.gui import theme
    win = window()
    b = win.buttons["icloud"]
    assert b.text().strip() == "iCloud"                     # the glyph is no longer in the text
    if not theme.has_icon_font():
        assert b.icon().isNull()                            # plain text on old systems
        return
    size = b.iconSize()
    off = b.icon().pixmap(size, QIcon.Mode.Normal, QIcon.State.Off).toImage()
    on = b.icon().pixmap(size, QIcon.Mode.Normal, QIcon.State.On).toImage()
    assert size.width() >= 18 and off != on                  # accent colour when selected
    gctx.settings_service.update(theme="dark")
    win.apply_theme()
    dark_off = win.buttons["icloud"].icon().pixmap(size, QIcon.Mode.Normal, QIcon.State.Off).toImage()
    assert dark_off != off                                   # redrawn for the dark theme


def test_page_fade_follows_the_windows_setting(gctx, qtbot, window, monkeypatch):
    from PySide6.QtWidgets import QGraphicsOpacityEffect
    from app.gui import main_window
    win = window()
    win.show()
    monkeypatch.setattr(main_window, "animations_enabled", lambda: False)
    win.go("icloud")
    assert win.stack.currentWidget().graphicsEffect() is None
    monkeypatch.setattr(main_window, "animations_enabled", lambda: True)
    win.go("dashboard")
    page = win.stack.currentWidget()
    assert isinstance(page.graphicsEffect(), QGraphicsOpacityEffect)
    qtbot.waitUntil(lambda: page.graphicsEffect() is None, timeout=2000)   # removed afterwards
    win.go("dashboard")                                                    # same page: no fade
    assert page.graphicsEffect() is None


def test_title_bar_follows_the_theme(gctx, qtbot, window, monkeypatch):
    from app.gui import main_window
    calls = []
    monkeypatch.setattr(main_window, "style_title_bar", lambda w, dark: calls.append(dark))
    win = window()
    win.show()
    gctx.settings_service.update(theme="dark")
    win.apply_theme()
    assert calls and calls[-1] is True
    gctx.settings_service.update(theme="light")
    win.apply_theme()
    assert calls[-1] is False


def test_windows_helpers_are_safe_everywhere(qapp):
    from PySide6.QtWidgets import QWidget
    from app.gui.windows_look import animations_enabled, style_title_bar
    assert animations_enabled() in (True, False)
    assert style_title_bar(QWidget(), True) in (True, False)   # offscreen: nothing to style


def test_dialogs_get_the_same_title_bar(gctx, qtbot, window, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from app.gui import windows_look
    calls = []
    monkeypatch.setattr(windows_look, "style_title_bar", lambda w, dark: calls.append((w, dark)))
    gctx.settings_service.update(theme="dark")
    win = window()
    win.show()
    d = QDialog(win)
    d.show()
    assert (d, True) in calls
    d.close()
