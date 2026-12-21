"""The photo tile shared by My Backup and the iCloud page: square, the picture fills it, the
name shows on hover, a tick for "in backup", month headings and a tile-size slider."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QListView, QSlider, QStyle, QStyledItemDelegate

TILE_SIZES = (112, 156, 220)          # small, medium, large (thumbnails are 256 px)
DEFAULT_STEP = 1
HEADER_ROLE = Qt.ItemDataRole.UserRole + 1     # True for a month heading
HEADER_HEIGHT = 44
SPACING = 4


def month_title(when: str | None) -> str:
    """ "December 2026" for an ISO date (the month on this PC), "Date unknown" when there is none."""
    from app.gui.widgets import local_time
    try:
        d = datetime.fromisoformat(when or "")
    except ValueError:
        return "Date unknown"
    if d.tzinfo is not None:
        d = local_time(d)
    return f"{d:%B} {d.year}"


def paint_tile(p: QPainter, rect: QRect, pm: QPixmap | None, pal, *, selected: bool,
               hover: bool, name: str = "", badge: str | None = None,
               in_backup: bool = False) -> None:
    """One square tile. `badge` is a short mark for videos ("▶") and Live Photo videos."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    box = rect.adjusted(2, 2, -2, -2)
    path = QPainterPath()
    path.addRoundedRect(box, 6, 6)
    p.setClipPath(path)
    p.fillRect(box, QColor(pal.card_hover))
    if pm is not None and not pm.isNull():
        scaled = pm.scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap(box.left() - (scaled.width() - box.width()) // 2,
                     box.top() - (scaled.height() - box.height()) // 2, scaled)
    if hover and name:
        shade = QLinearGradient(0, box.bottom() - 36, 0, box.bottom())
        shade.setColorAt(0, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 170))
        p.fillRect(QRect(box.left(), box.bottom() - 36, box.width(), 37), shade)
        p.setPen(QColor("white"))
        text = QRect(box.left() + 8, box.bottom() - 24, box.width() - 16, 20)
        p.drawText(text, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, text.width()))
    p.setClipping(False)
    if badge:
        b = QRect(box.left() + 6, box.top() + 6, 22, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawRoundedRect(b, 4, 4)
        p.setPen(QColor("white"))
        p.drawText(b, Qt.AlignmentFlag.AlignCenter, badge)
    if in_backup:
        dot = QRect(box.right() - 25, box.top() + 6, 19, 19)
        p.setPen(QPen(QColor("white"), 1.5))
        p.setBrush(QColor(pal.good))
        p.drawEllipse(dot)
        p.drawText(dot, Qt.AlignmentFlag.AlignCenter, "✓")
    if selected:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(pal.accent), 3))
        p.drawRoundedRect(box.adjusted(1, 1, -1, -1), 6, 6)
    elif hover:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(pal.accent), 1))
        p.drawRoundedRect(box, 6, 6)
    p.restore()


def paint_header(p: QPainter, rect: QRect, text: str, pal) -> None:
    p.save()
    f = QFont(p.font())
    f.setPointSizeF(12.5)
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    p.setPen(QColor(pal.text))
    p.drawText(rect.adjusted(4, 10, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
               text)
    p.restore()


class TileDelegate(QStyledItemDelegate):
    """Paints tiles and month headings. `describe(index)` returns (name, badge, in_backup)."""

    def __init__(self, view: QListView, palette, describe) -> None:
        super().__init__(view)
        self.view, self.palette, self.describe = view, palette, describe

    def sizeHint(self, option, index) -> QSize:
        if index.data(HEADER_ROLE):
            return QSize(max(self.view.viewport().width() - 2 * SPACING - 2, 100), HEADER_HEIGHT)
        return self.view.iconSize()

    def paint(self, p: QPainter, option, index) -> None:
        pal = self.palette()
        if index.data(HEADER_ROLE):
            paint_header(p, option.rect, index.data(Qt.ItemDataRole.DisplayRole) or "", pal)
            return
        name, badge, in_backup = self.describe(index)
        paint_tile(p, option.rect, index.data(Qt.ItemDataRole.DecorationRole), pal,
                   selected=bool(option.state & QStyle.StateFlag.State_Selected),
                   hover=bool(option.state & QStyle.StateFlag.State_MouseOver),
                   name=name, badge=badge, in_backup=in_backup)


def make_grid(palette, describe, *, headers: bool = False) -> QListView:
    """An icon grid with the shared tiles. With `headers`, items have their own sizes so a
    month heading can take a whole line."""
    view = QListView()
    view.setViewMode(QListView.ViewMode.IconMode)
    view.setResizeMode(QListView.ResizeMode.Adjust)
    view.setMovement(QListView.Movement.Static)
    view.setUniformItemSizes(not headers)
    view.setSpacing(SPACING)
    view.setMouseTracking(True)
    view.setWordWrap(False)
    view.setIconSize(QSize(TILE_SIZES[DEFAULT_STEP], TILE_SIZES[DEFAULT_STEP]))
    view.setItemDelegate(TileDelegate(view, palette, describe))
    return view


class SizeSlider(QSlider):
    """Small, medium or large tiles for `view`."""

    def __init__(self, view: QListView) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.view = view
        self.setRange(0, len(TILE_SIZES) - 1)
        self.setPageStep(1)
        self.setFixedWidth(90)
        self.setValue(DEFAULT_STEP)
        self.setToolTip("Tile size")
        self.setAccessibleName("Tile size")
        self.valueChanged.connect(self._apply)

    def _apply(self, step: int) -> None:
        size = TILE_SIZES[step]
        self.view.setIconSize(QSize(size, size))
        self.view.doItemsLayout()
