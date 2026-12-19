"""Windows touches: a dark title bar in dark mode, Mica on the Windows 11 title bar, and the
"animation effects" setting. Everything is optional: on Windows 10, under other platforms
and in tests these do nothing."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

SPI_GETCLIENTAREAANIMATION = 0x1042
DWMWA_USE_IMMERSIVE_DARK_MODE = 20          # 19 on Windows 10 1809-1909
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_SYSTEMBACKDROP_TYPE = 38              # Windows 11 22H2 and newer
DWMSBT_MAINWINDOW = 2                       # Mica


def animations_enabled() -> bool:
    """False when "Animation effects" is off in Windows settings."""
    if sys.platform != "win32":
        return True
    value = ctypes.c_int(1)
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0,
                                                        ctypes.byref(value), 0)
    except (AttributeError, OSError):
        return True
    return bool(value.value) if ok else True


def _dwm_set(hwnd: int, attribute: int, value: int) -> bool:
    v = ctypes.c_int(value)
    return ctypes.windll.dwmapi.DwmSetWindowAttribute(
        ctypes.c_void_p(hwnd), attribute, ctypes.byref(v), ctypes.sizeof(v)) == 0


def style_title_bar(widget: QWidget, dark: bool) -> bool:
    """Dark or light title bar to match the theme, Mica where Windows 11 offers it."""
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return False
    try:
        hwnd = int(widget.winId())
        ok = (_dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, int(dark))
              or _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, int(dark)))
        _dwm_set(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_MAINWINDOW)    # fails quietly on Windows 10
        return ok
    except (AttributeError, OSError):
        return False


class TitleBars(QObject):
    """Gives every window and dialog the title bar of the current theme when it opens."""

    def eventFilter(self, obj, event) -> bool:
        if (event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow()
                and obj.windowType() in (Qt.WindowType.Window, Qt.WindowType.Dialog)):   # not menus
            window = QGuiApplication.palette().color(QPalette.ColorRole.Window)
            style_title_bar(obj, window.lightness() < 128)
        return False


def install_title_bars(owner: QObject) -> TitleBars:
    from PySide6.QtWidgets import QApplication
    f = TitleBars(owner)
    QApplication.instance().installEventFilter(f)
    return f


def fade_in(widget: QWidget, ms: int = 170) -> None:
    """Fade a page in; the effect is removed again when done (it slows painting)."""
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.finished.connect(lambda: widget.setGraphicsEffect(None))
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
