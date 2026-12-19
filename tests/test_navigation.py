"""Design 3: six sidebar entries, tabbed sections, one account card, a status dot."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox

from tests.test_gui import family, gctx, window  # noqa: F401


def test_sidebar_has_six_entries(gctx, qtbot, window):
    win = window()
    labels = [b.accessibleName() for b in win.buttons.values()]
    assert labels == ["Home", "iCloud", "My Backup", "Activity", "Account", "Settings"]
    sidebar = win.buttons["dashboard"].parentWidget()
    assert not sidebar.findChildren(QComboBox)          # the account card replaced the list


def test_every_page_key_still_opens(gctx, qtbot, window):
    from app.gui.main_window import PAGE_KEYS
    win = window()
    assert set(PAGE_KEYS) == set(win.pages)
    for key in PAGE_KEYS:
        win.go(key)
        assert win.current_page() is win.pages[key]


def test_tab_opens_inside_its_section(gctx, qtbot, window):
    win = window()
    win.show()
    win.go("videos")
    section = win.sections["backup"]
    assert win.stack.currentWidget() is section
    assert win.buttons["backup"].isChecked()
    assert section.tab_buttons["videos"].isChecked()
    assert not win.pages["videos"].title_label.isVisible()     # the section shows the title
    assert section.title.text() == "My Backup"


def test_clicking_a_tab_switches_page(gctx, qtbot, window):
    win = window()
    win.show()
    win.go("settings")
    win.sections["settings"].tab_buttons["storage"].click()
    assert win.current_page() is win.pages["storage"]
    assert [b.text() for b in win.sections["settings"].tab_buttons.values()] == \
        ["General", "Storage", "About"]


def test_section_remembers_its_tab(gctx, qtbot, window):
    win = window()
    win.go("albums")
    win.go("dashboard")
    win.buttons["backup"].click()
    assert win.current_page() is win.pages["albums"]


def test_account_card_lists_accounts_and_switches(gctx, family, qtbot, window):
    win = window()
    win.show()
    card = win.account_card
    texts = [a.text() for a in card.menu().actions() if not a.isSeparator()]
    assert "Sara (sara@example.com)" in texts and "Add account…" in texts
    card.account_actions[family].trigger()
    qtbot.waitUntil(lambda: win.ctx.account_id == family, timeout=3000)
    assert card.name.text() == "Sara"
    assert card.account_actions[family].isChecked()


def test_worker_dot_replaces_the_text(gctx, qtbot, window):
    win = window()
    win.client.is_alive = lambda: False
    win.refresh()
    assert "not running" in win.worker_dot.toolTip()
    win.client.is_alive = lambda: True
    win.refresh()
    assert "is running" in win.worker_dot.toolTip()
    assert not hasattr(win, "worker_label")


def test_account_card_shows_short_ids_whole_and_long_ids_shortened(gctx, qtbot, window):
    win = window()
    win.show()
    card = win.account_card
    label = card.apple_id
    fits = label.fontMetrics().horizontalAdvance("me@example.com") <= label.width()
    assert (label.text() == "me@example.com") == fits      # shortened only when it must be
    long_id = "a.very.long.apple.id.for.testing@example-family-domain.com"
    card._show({"account_identifier": long_id, "display_name": ""})
    assert "…" in card.apple_id.text() and long_id in card.toolTip()
