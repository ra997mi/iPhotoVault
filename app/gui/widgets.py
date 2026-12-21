"""Small reusable widgets and formatting helpers."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QPointF, Qt, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)


def human_bytes(n: float | int | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def local_time(dt: datetime) -> datetime:
    """`dt` in this PC's time zone. Windows cannot convert dates before 1970: those get
    today's standard offset, which is close enough for a date."""
    try:
        return dt.astimezone()
    except (OSError, OverflowError):
        return dt.astimezone(timezone(timedelta(seconds=-time.timezone)))


def utc_midnight(year: int, month: int, day: int) -> str:
    """The start of a day on this PC, written as the database writes capture dates (UTC)."""
    try:
        start = datetime(year, month, day).astimezone(timezone.utc)
    except (OSError, OverflowError):
        start = datetime(year, month, day, tzinfo=timezone(timedelta(seconds=-time.timezone))) \
            .astimezone(timezone.utc)
    return start.isoformat(timespec="seconds")


def human_time(iso: str | None, *, relative: bool = True) -> str:
    if not iso:
        return "—"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = local_time(dt)
    if relative:
        delta = (datetime.now(timezone.utc) - dt).total_seconds()
        future = delta < 0
        d = abs(delta)
        if d < 60:
            return "just now"
        elif d < 3600:
            text = f"{int(d // 60)} min"
        elif d < 86400:
            text = f"{int(d // 3600)} h {int(d % 3600 // 60)} min"
        else:
            return local.strftime("%d %b %Y, %H:%M")
        return f"in {text}" if future else f"{text} ago"
    return local.strftime("%d %b %Y, %H:%M")


def open_path(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def show_in_folder(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        open_path(os.path.dirname(path))


def breakable(path: str) -> str:
    """Let long Windows paths wrap after each backslash in labels."""
    return path.replace("\\", "\\\u200b")


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(6)


class StatCard(Card):
    def __init__(self, title: str, value: str = "—", caption: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.glyph = QLabel("")
        self.glyph.setObjectName("StatGlyph")
        self.glyph.hide()
        self.title = QLabel(title)
        self.title.setObjectName("StatTitle")
        head.addWidget(self.glyph)
        head.addWidget(self.title, 1)
        self.value = QLabel(value)
        self.value.setObjectName("StatValue")
        self.caption = QLabel(caption)
        self.caption.setProperty("sub", True)
        self.caption.setWordWrap(True)
        self.body.addLayout(head)
        for w in (self.value, self.caption):
            self.body.addWidget(w)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(170)

    def set_glyph(self, glyph: str) -> None:
        """A small Segoe Fluent Icons symbol before the title (skipped without that font)."""
        from app.gui.theme import icon_font
        family = icon_font()
        if family is None:
            return
        f = QFont(family)
        f.setPointSizeF(11)
        self.glyph.setFont(f)
        self.glyph.setText(glyph)
        self.glyph.show()

    def set(self, value: str, caption: str | None = None) -> None:
        self.value.setText(value)
        if caption is not None:
            self.caption.setText(caption)


class StatusDot(QLabel):
    COLORS = {"good": "#0F7B0F", "warn": "#C27C0E", "bad": "#C42B1C", "busy": "#005FB8",
              "idle": "#8A8A8A"}

    def __init__(self, parent: QWidget | None = None, size: int = 14) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.set("idle")

    def set(self, kind: str) -> None:
        self.setStyleSheet(f"background:{self.COLORS.get(kind, '#8A8A8A')}; "
                           f"border-radius:{self.width() // 2}px;")


class Page(QWidget):
    """Scrollable page with a title and subtitle."""

    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None,
                 scroll: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        inner.setObjectName("Page")
        self.content = QVBoxLayout(inner)
        self.content.setContentsMargins(32, 24, 32, 24)
        self.content.setSpacing(14)
        t = QLabel(title)
        t.setObjectName("PageTitle")
        self.title_label = t
        self.content.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("PageSubtitle")
            s.setWordWrap(True)
            self.content.addWidget(s)
        if scroll:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(inner)
            outer.addWidget(area)
        else:
            outer.addWidget(inner)

    def refresh(self, state: dict) -> None:  # overridden by pages that show live data
        pass


def primary(button: QPushButton) -> QPushButton:
    button.setProperty("primary", True)
    return button


def row(*widgets, stretch: bool = True) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(8)
    for w in widgets:
        lay.addWidget(w)
    if stretch:
        lay.addStretch(1)
    return lay


def confirm(parent: QWidget, title: str, text: str) -> bool:
    return QMessageBox.question(parent, title, text) == QMessageBox.StandardButton.Yes


def label(text: str, *, sub: bool = False, wrap: bool = True, selectable: bool = False) -> QLabel:
    l = QLabel(text)
    l.setWordWrap(wrap)
    if sub:
        l.setProperty("sub", True)
    if selectable:
        l.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return l


def eye_icon(crossed: bool) -> QIcon:
    """An eye (show password) or a crossed eye (hide it), drawn so it needs no icon font."""
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#8a8f98"), 2.2)
    p.setPen(pen)
    path = QPainterPath()
    path.moveTo(4, 16)
    path.quadTo(16, 4, 28, 16)
    path.quadTo(16, 28, 4, 16)
    p.drawPath(path)
    p.setBrush(QColor("#8a8f98"))
    p.drawEllipse(QPointF(16, 16), 4, 4)
    if crossed:
        p.drawLine(QPointF(6, 26), QPointF(26, 6))
    p.end()
    return QIcon(pm)
