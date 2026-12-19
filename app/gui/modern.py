"""Modern Windows 11 touches: account avatars, a progress ring, a recent-photos strip,
soft shadows and the start-up splash screen. Everything is painted with Qt."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QGraphicsDropShadowEffect, QHBoxLayout,
                               QSplashScreen, QToolButton, QWidget)

AVATAR_COLORS = ["#0078D4", "#8764B8", "#038387", "#CA5010", "#C239B3", "#498205", "#DA3B01",
                 "#005B70"]


def initials(name: str) -> str:
    name = (name or "").split("@")[0].replace(".", " ").replace("_", " ").strip()
    parts = [p for p in name.split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][0].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def avatar_color(apple_id: str) -> str:
    digest = hashlib.sha256((apple_id or "").lower().encode()).digest()
    return AVATAR_COLORS[digest[0] % len(AVATAR_COLORS)]


def add_shadow(widget: QWidget, dark: bool) -> None:
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(24)
    effect.setOffset(0, 4)
    effect.setColor(QColor(0, 0, 0, 100 if dark else 22))
    widget.setGraphicsEffect(effect)


# ------------------------------------------------------------------ avatars
class Avatar(QAbstractButton):
    SIZE = 36

    def __init__(self, text: str, color: str, tooltip: str, parent=None) -> None:
        super().__init__(parent)
        self.text_, self.color = text, color
        self.ring = "#0078D4"
        self.setCheckable(True)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.SIZE + 6, self.SIZE + 6)

    def sizeHint(self) -> QSize:
        return QSize(self.SIZE + 6, self.SIZE + 6)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(3, 3, self.SIZE, self.SIZE)
        if self.isChecked():
            p.setPen(QPen(QColor(self.ring), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(r.adjusted(-2, -2, 2, 2))
        p.setPen(Qt.PenStyle.NoPen)
        fill = QColor(self.color)
        if self.underMouse() and not self.isChecked():
            fill = fill.lighter(115)
        p.setBrush(fill)
        p.drawEllipse(r.adjusted(2, 2, -2, -2))
        p.setPen(QColor("white"))
        f = QFont(self.font())
        f.setPointSizeF(10 if len(self.text_) < 2 else 9)
        f.setBold(True)
        p.setFont(f)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text_)


# ------------------------------------------------------------------ progress ring
class ProgressRing(QWidget):
    """Percent while backing up (spins when the total is unknown), a tick when all is well,
    "!" when something needs attention."""

    def __init__(self, parent=None, size: int = 64) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.state = "idle"
        self.value: int | None = 0
        self.color = QColor("white")
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._spin)

    def _spin(self) -> None:
        self._angle = (self._angle + 8) % 360
        self.update()

    def set_state(self, state: str, value: float | None = None) -> None:
        self.state = state
        self.value = None if value is None else max(0, min(100, int(round(value))))
        spinning = state == "busy" and self.value is None
        if spinning and not self._timer.isActive():
            self._timer.start()
        elif not spinning:
            self._timer.stop()
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = 5
        r = QRectF(w, w, self.width() - 2 * w, self.height() - 2 * w)
        track = QColor(self.color)
        track.setAlpha(60)
        p.setPen(QPen(track, w))
        p.drawEllipse(r)
        pen = QPen(self.color, w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        if self.state == "busy":
            if self.value is None:
                p.drawArc(r, (90 - self._angle) * 16, -90 * 16)
            else:
                p.drawArc(r, 90 * 16, int(-360 * 16 * self.value / 100))
                self._center(p, f"{self.value}%", 11)
            return
        p.drawEllipse(r)
        self._center(p, {"ok": "✓", "attention": "!"}.get(self.state, "•"), 18)

    def _center(self, p: QPainter, text: str, size: float) -> None:
        f = QFont(self.font())
        f.setPointSizeF(size)
        f.setBold(True)
        p.setFont(f)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, text)


class HeroCard(QWidget):
    """The dashboard status card, painted with a soft accent gradient."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Hero")
        self.top, self.bottom = QColor("#0078D4"), QColor("#4CA0E0")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def set_colors(self, a: str, b: str) -> None:
        self.top, self.bottom = QColor(a), QColor(b)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        g = QLinearGradient(0, 0, self.width(), self.height())
        g.setColorAt(0, self.top)
        g.setColorAt(1, self.bottom)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 12, 12)
        p.fillPath(path, g)


# ------------------------------------------------------------------ recent strip
class RecentStrip(QWidget):
    """The latest photos and videos of the account shown; click one to open Photos."""

    LIMIT = 8
    TILE = 96
    opened = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(10)
        self._tiles: list[QToolButton] = []
        self._shas: list[str] = []

    def count(self) -> int:
        return len(self._tiles)

    def set_items(self, rows, root: Path, thumbs) -> None:
        rows = list(rows)[:self.LIMIT]
        shas = [r["sha256"] for r in rows]
        if shas == self._shas:
            self.refresh_pixmaps(rows, root, thumbs)
            return
        while self._lay.count():
            w = self._lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._tiles, self._shas = [], shas
        for r in rows:
            b = QToolButton()
            b.setObjectName("RecentTile")
            b.setFixedSize(self.TILE, self.TILE)
            b.setIconSize(QSize(self.TILE - 8, self.TILE - 8))
            b.setToolTip(r["filename"])
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(self.opened.emit)
            self._tiles.append(b)
            self._lay.addWidget(b)
        self._lay.addStretch(1)
        self.refresh_pixmaps(rows, root, thumbs)

    def refresh_pixmaps(self, rows, root: Path, thumbs) -> None:
        size = QSize(self.TILE - 8, self.TILE - 8)
        for b, r in zip(self._tiles, rows):
            src = root / r["local_path"].replace("\\", "/")
            pm = thumbs.get(r["sha256"], src, r["media_type"], size)
            b.setIcon(rounded(pm, size, 8))


def rounded(pm: QPixmap, size: QSize, radius: int) -> QPixmap:
    """`pm` cropped to fill `size`, with rounded corners."""
    out = QPixmap(size)
    out.fill(Qt.GlobalColor.transparent)
    if pm.isNull():
        return out
    scaled = pm.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size.width(), size.height()), radius, radius)
    p.setClipPath(path)
    p.drawPixmap((size.width() - scaled.width()) // 2, (size.height() - scaled.height()) // 2,
                 scaled)
    p.end()
    return out


# ------------------------------------------------------------------ splash
def should_show_splash() -> bool:
    return os.environ.get("QT_QPA_PLATFORM", "").lower() not in ("offscreen", "minimal")


def make_splash(dpr: float | None = None) -> QSplashScreen:
    """Drawn at the screen's real scale (125-200% on most laptops), so it stays sharp."""
    from PySide6.QtGui import QGuiApplication
    from app import DISPLAY_NAME, __version__
    from app.gui.icons import draw_icon
    if dpr is None:
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen is not None else 1.0
    w, h = 460, 260
    pm = QPixmap(round(w * dpr), round(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0, QColor("#005FB8"))
    g.setColorAt(1, QColor("#3AA0E8"))
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), 16, 16)
    p.fillPath(path, g)
    icon = draw_icon(round(72 * dpr))          # drawn in code at full resolution
    icon.setDevicePixelRatio(dpr)
    p.drawPixmap((w - 72) // 2, 48, icon)
    p.setPen(QColor("white"))
    f = QFont()
    f.setFamilies(["Segoe UI Variable Display", "Segoe UI"])     # Windows 10 has only Segoe UI
    f.setPointSizeF(22)
    f.setBold(True)
    p.setFont(f)
    p.drawText(QRectF(0, 132, w, 40), Qt.AlignmentFlag.AlignCenter, DISPLAY_NAME)
    f.setPointSizeF(10)
    f.setBold(False)
    p.setFont(f)
    subtitle = f"Version {__version__}  ·  Your iCloud Photos, kept safe"
    p.drawText(QRectF(0, 176, w, 24), Qt.AlignmentFlag.AlignCenter, subtitle)
    p.drawText(QRectF(0, h - 36, w, 20), Qt.AlignmentFlag.AlignCenter, "Starting…")
    p.end()
    splash = QSplashScreen(pm, Qt.WindowType.WindowStaysOnTopHint)
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    splash.setProperty("title", DISPLAY_NAME)
    splash.setProperty("subtitle", subtitle)
    return splash
