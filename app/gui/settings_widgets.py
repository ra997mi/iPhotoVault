"""Settings controls: a Windows 11 switch, and lists of readable choices ("1 hour")."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QCheckBox, QComboBox

SWITCH_W, SWITCH_H = 40, 20


def human_duration(seconds: int) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        m, rest = divmod(s, 60)
        return f"{m} min" + (f" {rest} s" if rest else "")
    h, rest = divmod(s, 3600)
    m = rest // 60
    if m:
        return f"{h} h {m} min"
    return f"{h} hour" + ("s" if h != 1 else "")


class Toggle(QCheckBox):
    """An on/off switch with its text on the right. Still a QCheckBox for code and tests."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(SWITCH_W + 12 + fm.horizontalAdvance(self.text()) + 4,
                     max(SWITCH_H + 6, fm.height() + 6))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = (self.height() - SWITCH_H) / 2
        track = QRectF(1, y, SWITCH_W, SWITCH_H)
        r = SWITCH_H / 2
        enabled = self.isEnabled()
        on = self.isChecked()
        accent = self.palette().color(QPalette.ColorRole.Highlight)       # the theme's colours
        grey = self.palette().color(QPalette.ColorRole.PlaceholderText)
        if on:
            c = QColor(accent)
            if not enabled:
                c.setAlpha(90)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
        else:
            c = QColor(grey)
            if not enabled:
                c.setAlpha(90)
            p.setPen(c)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(track, r, r)
        knob = 12 if (self.underMouse() and enabled) else 10
        cx = track.right() - r if on else track.left() + r
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("white") if on else (grey if enabled else c))
        p.drawEllipse(QRectF(cx - knob / 2, track.center().y() - knob / 2, knob, knob))
        p.setPen(self.palette().color(self.foregroundRole()))
        if not enabled:
            p.setOpacity(0.5)
        p.drawText(QRectF(SWITCH_W + 12, 0, self.width() - SWITCH_W - 12, self.height()),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self.text())

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class Choices(QComboBox):
    """A list of preset values with readable names. A saved value that is not a preset is
    shown as an extra entry, so nothing is changed by just opening Settings."""

    def __init__(self, presets: list[tuple[int, str]], describe) -> None:
        super().__init__()
        self.describe = describe
        for value, text in presets:
            self.addItem(text, value)

    def setValue(self, value: int) -> None:
        i = self.findData(int(value))
        if i < 0:
            values = [self.itemData(k) for k in range(self.count())]
            i = sum(1 for v in values if v < value)
            self.insertItem(i, self.describe(int(value)), int(value))
        self.setCurrentIndex(i)

    def value(self) -> int:
        return int(self.currentData())


def minutes(presets: list[int]) -> Choices:
    return Choices([(m, human_duration(m * 60)) for m in presets], lambda m: human_duration(m * 60))


def seconds(presets: list[int]) -> Choices:
    return Choices([(s, human_duration(s)) for s in presets], human_duration)


def days(presets: list[tuple[int, str]]) -> Choices:
    return Choices(presets, lambda d: "Never" if d == 0 else f"Every {d} days")


def speed(presets: list[int]) -> Choices:
    def text(kbps: int) -> str:
        if kbps == 0:
            return "Unlimited"
        return f"{kbps / 1024:g} MB/s" if kbps >= 1024 else f"{kbps} KB/s"
    return Choices([(k, text(k)) for k in presets], text)
