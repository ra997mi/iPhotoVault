"""Application icon: a white photo with a green shield and tick ("your photos are safe").
Drawn in code; `scripts/make_icon.py` builds assets/icons/photovault.ico from this drawing,
one picture per size. Sizes of 24 px and less are drawn simpler so they stay readable."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

ICON_FILE = Path(__file__).resolve().parents[2] / "assets" / "icons" / "photovault.ico"

BLUE_TOP, BLUE_BOTTOM = "#2F80ED", "#1B4FC4"
GREEN, SUN = "#22B573", "#FFC83D"


def _round_pen(color: str, width: float) -> QPen:
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


def _tick(p: QPainter, cx: float, cy: float, r: float, width: float) -> None:
    path = QPainterPath()
    path.moveTo(cx - r * 0.45, cy + r * 0.02)
    path.lineTo(cx - r * 0.1, cy + r * 0.36)
    path.lineTo(cx + r * 0.48, cy - r * 0.34)
    p.setPen(_round_pen("white", width))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)


def _shield(cx: float, cy: float, w: float) -> QPainterPath:
    path = QPainterPath()
    path.moveTo(cx, cy - w * 0.55)
    path.cubicTo(cx + w * 0.25, cy - w * 0.42, cx + w * 0.42, cy - w * 0.42, cx + w * 0.5, cy - w * 0.42)
    path.cubicTo(cx + w * 0.52, cy + w * 0.1, cx + w * 0.3, cy + w * 0.42, cx, cy + w * 0.58)
    path.cubicTo(cx - w * 0.3, cy + w * 0.42, cx - w * 0.52, cy + w * 0.1, cx - w * 0.5, cy - w * 0.42)
    path.cubicTo(cx - w * 0.42, cy - w * 0.42, cx - w * 0.25, cy - w * 0.42, cx, cy - w * 0.55)
    return path


def draw_icon(size: int = 256) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 256
    small = size <= 24

    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0, QColor(BLUE_TOP))
    grad.setColorAt(1, QColor(BLUE_BOTTOM))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(grad))
    p.drawRoundedRect(QRectF(8 * s, 8 * s, 240 * s, 240 * s), 56 * s, 56 * s)

    # the photo: a white card with a mountain (and a sun when there is room)
    card = QRectF(40 * s, 56 * s, 160 * s, 128 * s) if small else QRectF(44 * s, 58 * s, 150 * s, 120 * s)
    p.setBrush(QColor("white"))
    p.drawRoundedRect(card, 18 * s, 18 * s)
    inner = card.adjusted(16 * s, 16 * s, -16 * s, -16 * s)
    area = inner.adjusted(0, inner.height() * 0.15, 0, 0)
    x, y, w, h = area.x(), area.y(), area.width(), area.height()
    p.save()
    clip = QPainterPath()
    clip.addRoundedRect(inner, 8 * s, 8 * s)
    p.setClipPath(clip)
    hill = QPainterPath()
    hill.moveTo(x, y + h)
    hill.lineTo(x + w * 0.36, y + h * 0.42)
    hill.lineTo(x + w * 0.58, y + h * 0.70)
    hill.lineTo(x + w * 0.72, y + h * 0.54)
    hill.lineTo(x + w, y + h)
    hill.closeSubpath()
    p.setBrush(QColor(BLUE_TOP))
    p.drawPath(hill)
    if not small:
        p.setBrush(QColor(SUN))
        p.drawEllipse(QPointF(x + w * 0.74, y + h * 0.22), w * 0.09, w * 0.09)
    p.restore()

    if small:      # a round green badge reads better than a shield at taskbar and tray sizes
        cx, cy, r = 188 * s, 188 * s, 46 * s
        p.setPen(QPen(QColor("white"), max(1.5, 9 * s)))
        p.setBrush(QColor(GREEN))
        p.drawEllipse(QPointF(cx, cy), r, r)
        _tick(p, cx, cy, r, max(1.5, 9 * s))
    else:
        cx, cy = 186 * s, 180 * s
        p.setPen(QPen(QColor("white"), 8 * s))
        p.setBrush(QColor(GREEN))
        p.drawPath(_shield(cx, cy, 84 * s))
        _tick(p, cx + 1 * s, cy + 1 * s, 38 * s, 9 * s)
    p.end()
    return pm


def app_icon() -> QIcon:
    if ICON_FILE.exists():
        return QIcon(str(ICON_FILE))
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(draw_icon(size))
    return icon
