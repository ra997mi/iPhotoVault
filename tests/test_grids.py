"""Design 4: photo grids - square tiles, month headings, details only on selection, tile size."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QStyleOptionViewItem

from tests.test_gui import gctx, window  # noqa: F401


def photos(win, qtbot):
    win.show()
    win.go("photos")
    b = win.pages["photos"].browser
    qtbot.waitUntil(lambda: b.model.count() == 12, timeout=5000)
    return b


def test_month_title():
    from app.gui.tiles import month_title
    assert month_title("2026-12-18T10:00:00+00:00") == "December 2026"
    assert month_title("2025-03-01") == "March 2025"
    assert month_title(None) == "Date unknown"
    assert month_title("garbage") == "Date unknown"


def test_photos_are_grouped_by_month(gctx, qtbot, window):
    from app.gui.tiles import HEADER_ROLE, month_title
    b = photos(window(), qtbot)
    m = b.model
    assert m.index(0).data(HEADER_ROLE)                       # the list starts with a heading
    assert not (m.flags(m.index(0)) & Qt.ItemFlag.ItemIsSelectable)
    headers, current = [], None
    for i in range(m.rowCount()):
        idx = m.index(i)
        if idx.data(HEADER_ROLE):
            current = idx.data(Qt.ItemDataRole.DisplayRole)
            headers.append(current)
        else:
            assert month_title(idx.data(Qt.ItemDataRole.UserRole)["capture_date"]) == current
    assert len(headers) == len(set(headers)) >= 2             # each month once
    assert m.rowCount() == 12 + len(headers)
    assert m.index_of(0).data(Qt.ItemDataRole.UserRole) is m.rows[0]


def test_heading_takes_a_whole_line(gctx, qtbot, window):
    from app.gui.tiles import HEADER_ROLE
    b = photos(window(), qtbot)
    qtbot.wait(100)
    m, v = b.model, b.view
    rows = [i for i in range(1, m.rowCount()) if m.index(i).data(HEADER_ROLE)]
    head = v.visualRect(m.index(rows[0]))
    assert head.width() >= v.viewport().width() - 40
    assert v.visualRect(m.index(rows[0] - 1)).bottom() < head.top()     # tiles above it
    assert v.visualRect(m.index(rows[0] + 1)).top() > head.bottom() - 1  # tiles below it


def test_details_only_when_something_is_selected(gctx, qtbot, window):
    b = photos(window(), qtbot)
    assert not b.details.isVisible()
    b.view.setCurrentIndex(b.model.index_of(0))
    assert b.details.isVisible()
    b.close_details.click()
    assert not b.details.isVisible() and not b.view.selectionModel().hasSelection()
    b.view.setCurrentIndex(b.model.index_of(1))
    qtbot.keyClick(b.view, Qt.Key.Key_Escape)
    assert not b.details.isVisible()


def test_details_never_squash_the_page(gctx, qtbot, window):
    """The details panel scrolls inside itself. Without that, its height became the page's
    minimum and something gave way: the section's tabs lost their labels, or the panel
    itself was cut off."""
    win = window()
    b = photos(win, qtbot)
    win.resize(1280, 640)
    section = win.sections["backup"]
    tab = section.tab_buttons["photos"]
    b.view.setCurrentIndex(b.model.index_of(0))
    b.f_path.setText("C:\\" + "very long folder name\\" * 12 + "IMG_0001.JPG")
    qtbot.wait(50)
    assert b.details.isVisible()
    assert tab.height() >= tab.sizeHint().height()
    assert section.title.height() >= section.title.sizeHint().height()
    assert b.details.height() >= b.details.minimumSizeHint().height()


def test_tile_size_slider(gctx, qtbot, window):
    from app.gui.tiles import TILE_SIZES
    win = window()
    b = photos(win, qtbot)
    for step, size in enumerate(TILE_SIZES):
        b.size_slider.setValue(step)
        assert b.view.iconSize().width() == size
        idx = b.model.index_of(0)
        assert b.view.itemDelegate().sizeHint(QStyleOptionViewItem(), idx).width() == size
    page = win.pages["icloud"]
    page.size_slider.setValue(0)
    assert page.view.iconSize().width() == TILE_SIZES[0]


def test_video_placeholder_is_a_drawn_symbol(qtbot):
    from PySide6.QtGui import QColor
    from app.gui.thumbnails import placeholder
    img = placeholder("video", 160).toImage()
    background = img.pixelColor(4, 4)
    drawn = sum(img.pixelColor(x, y) != background for x in range(60, 100) for y in range(60, 100))
    assert drawn > 600                            # a solid play symbol, not thin text
    assert QColor(background).name() in ("#e8e8e8", "#3a3a3a")
