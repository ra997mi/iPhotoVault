"""Windows 11-inspired light and dark themes (Fluent colours, Segoe UI, rounded cards)."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import (QColor, QFontDatabase, QGuiApplication, QImage, QPainter, QPainterPath,
                           QPalette, QPen)


@dataclass(frozen=True)
class Palette:
    name: str
    window: str
    sidebar: str
    card: str
    card_hover: str
    border: str
    text: str
    subtext: str
    accent: str
    accent_hover: str
    on_accent: str
    good: str
    warn: str
    bad: str
    input_bg: str
    accent_soft: str


LIGHT = Palette("light", "#F4F6FA", "#EBEFF5", "#FFFFFF", "#F6F8FB", "#E3E7EE", "#1B1B1B",
                "#5F6670", "#005FB8", "#1A6FC0", "#FFFFFF", "#0F7B0F", "#9D5D00", "#C42B1C",
                "#FFFFFF", "#DCEAF7")
DARK = Palette("dark", "#1E1F22", "#18191B", "#2A2B2F", "#323338", "#3A3C41", "#FFFFFF",
               "#A8ACB3", "#4CC2FF", "#62CDFF", "#000000", "#6CCB5F", "#FCE100", "#FF99A4",
               "#2D2E32", "#1E3A4D")

ICON_FONT = "Segoe Fluent Icons"          # Windows 11
ICON_FONT_WIN10 = "Segoe MDL2 Assets"     # Windows 10: same symbols at the same code points
UI_FONTS = '"Segoe UI Variable Text", "Segoe UI", "Noto Sans", "DejaVu Sans", sans-serif'


def system_prefers_dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return False


def resolve(theme: str) -> Palette:
    if theme == "dark" or (theme == "system" and system_prefers_dark()):
        return DARK
    return LIGHT


def icon_font() -> str | None:
    """The Windows symbol font to use, or None (then menus and tiles show no icons)."""
    families = QFontDatabase.families()
    for name in (ICON_FONT, ICON_FONT_WIN10):
        if name in families:
            return name
    return None


def has_icon_font() -> bool:
    return icon_font() is not None


def glyph_icon(glyph: str, color: str, checked_color: str | None = None, px: int = 20):
    """A QIcon drawn from the Windows symbol font; `checked_color` for the On state."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QFont, QIcon, QPixmap
    icon = QIcon()
    family = icon_font()
    if family is None:
        return icon
    for scale in (1, 2):                       # sharp on 100 % and 200 % displays
        for state, c in ((QIcon.State.Off, color), (QIcon.State.On, checked_color or color)):
            pm = QPixmap(px * scale, px * scale)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            f = QFont(family)
            f.setPixelSize(round(px * 0.8 * scale))
            p.setFont(f)
            p.setPen(QColor(c))
            p.drawText(QRect(0, 0, px * scale, px * scale), int(Qt.AlignmentFlag.AlignCenter), glyph)
            p.end()
            pm.setDevicePixelRatio(scale)
            icon.addPixmap(pm, QIcon.Mode.Normal, state)
    return icon


def arrow_image(color: str, direction: str) -> str:
    """A small chevron (down or up) drawn once into a PNG, for the stylesheet's url()."""
    folder = Path(tempfile.gettempdir()) / "PhotoVault-ui"
    path = folder / f"chevron-{direction}-{color.lstrip('#')}.png"
    if path.is_file():
        return path.as_posix()
    folder.mkdir(parents=True, exist_ok=True)
    img = QImage(32, 32, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 3.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    line = QPainterPath()
    if direction == "up":
        line.moveTo(8, 20); line.lineTo(16, 12); line.lineTo(24, 20)
    else:
        line.moveTo(8, 12); line.lineTo(16, 20); line.lineTo(24, 12)
    p.drawPath(line)
    p.end()
    img.save(str(path), "PNG")
    return path.as_posix()


def stylesheet(p: Palette) -> str:
    down, up = arrow_image(p.subtext, "down"), arrow_image(p.subtext, "up")
    return f"""
* {{ font-family: {UI_FONTS}; font-size: 10pt; color: {p.text}; }}
QMainWindow, QDialog, #Page, QStackedWidget {{ background: {p.window}; }}
#Sidebar {{ background: {p.sidebar}; border-right: 1px solid {p.border}; }}
#AppTitle {{ font-size: 15pt; font-weight: 700; padding: 4px 8px 10px 8px; color: {p.accent}; }}
QPushButton#Nav {{ text-align: left; padding: 9px 14px; border: none; border-radius: 10px;
                   background: transparent; font-size: 10pt; margin: 1px 0; }}
QPushButton#Nav:hover {{ background: {p.card_hover}; }}
QPushButton#Nav:checked {{ background: {p.accent_soft}; color: {p.text}; font-weight: 600;
                           border-left: 3px solid {p.accent}; border-top-left-radius: 3px;
                           border-bottom-left-radius: 3px; }}
#NavSection {{ color: {p.subtext}; font-size: 8pt; font-weight: 700; letter-spacing: 1px;
               padding: 12px 14px 4px 14px; }}
#NavLine {{ background: {p.border}; margin: 0 8px; }}
QPushButton#AccountCard {{ text-align: left; background: {p.card}; border: 1px solid {p.border};
                         border-radius: 12px; padding: 0; margin: 2px 2px; min-height: 52px; }}
QPushButton#AccountCard:hover {{ background: {p.card_hover}; }}
QPushButton#AccountCard::menu-indicator {{ image: none; width: 0; }}
#AccountName {{ font-weight: 600; }}
QPushButton#Tab {{ background: transparent; border: none; border-radius: 0; padding: 6px 1px 7px 1px;
                  min-height: 0; color: {p.subtext}; font-size: 10.5pt;
                  border-bottom: 3px solid transparent; }}
QPushButton#Tab:hover {{ color: {p.text}; }}
QPushButton#Tab:checked {{ color: {p.text}; font-weight: 600; border-bottom: 3px solid {p.accent}; }}
#TabLine {{ background: {p.border}; }}
#SettingsHeading {{ font-size: 11pt; font-weight: 600; padding: 10px 2px 0 2px; }}
#PageTitle {{ font-size: 24pt; font-weight: 600; padding-bottom: 2px; }}
#HeroTitle {{ font-size: 17pt; font-weight: 600; color: white; background: transparent; }}
#HeroDetail {{ color: rgba(255, 255, 255, 0.88); background: transparent; }}
QPushButton#HeroButton {{ background: white; color: #005FB8; border: none; border-radius: 16px;
                          padding: 8px 18px; font-weight: 600; }}
QPushButton#HeroLink {{ background: transparent; color: white; border: none; padding: 2px 0;
                        text-decoration: underline; font-weight: 600; }}
QPushButton#HeroButton:hover {{ background: #EAF3FC; }}
#StatGlyph {{ color: {p.accent}; }}
QToolButton#RecentTile {{ background: {p.card}; border: 1px solid {p.border}; border-radius: 12px; }}
QToolButton#RecentTile:hover {{ border: 2px solid {p.accent}; }}
#PageSubtitle, .sub, QLabel[sub="true"] {{ color: {p.subtext}; }}
QLabel[wizardTitle="true"] {{ font-size: 20pt; font-weight: 600; }}
QLabel[error="true"] {{ color: {p.bad}; }}
QToolButton#Disclosure {{ background: transparent; border: none; color: {p.accent};
    font-weight: 600; padding: 4px 0; }}
QToolButton#Disclosure:hover {{ color: {p.accent_hover}; }}
#Card {{ background: {p.card}; border: 1px solid {p.border}; border-radius: 12px; }}
#StatValue {{ font-size: 18pt; font-weight: 600; }}
#StatTitle {{ color: {p.subtext}; font-size: 9pt; }}
#Banner {{ background: {p.card}; border: 1px solid {p.border}; border-radius: 12px; }}
#BannerTitle {{ font-size: 15pt; font-weight: 600; }}
QPushButton {{ background: {p.card}; border: 1px solid {p.border}; border-radius: 16px;
               padding: 7px 18px; min-height: 20px; }}
QPushButton:hover {{ background: {p.card_hover}; }}
QPushButton:disabled {{ color: {p.subtext}; }}
QPushButton#Danger {{ color: {p.bad}; border: 1px solid {p.bad}; }}
QPushButton[primary="true"] {{ background: {p.accent}; color: {p.on_accent}; border: 1px solid {p.accent}; }}
QPushButton[primary="true"]:hover {{ background: {p.accent_hover}; }}
QPushButton[primary="true"]:disabled {{ background: {p.border}; color: {p.subtext}; border: 1px solid {p.border}; }}
QLineEdit, QComboBox, QSpinBox, QDateEdit, QPlainTextEdit, QTextEdit {{
    background: {p.input_bg}; border: 1px solid {p.border}; border-bottom: 1px solid {p.subtext};
    border-radius: 8px; padding: 6px 10px; selection-background-color: {p.accent};
    selection-color: {p.on_accent}; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus {{ border-bottom: 2px solid {p.accent}; }}
QComboBox QAbstractItemView {{ background: {p.card}; border: 1px solid {p.border}; }}
QComboBox, QDateEdit {{ padding-right: 30px; }}
QComboBox::drop-down, QDateEdit::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
    width: 28px; border: none; background: transparent; }}
QComboBox::down-arrow, QDateEdit::down-arrow {{ image: url("{down}"); width: 12px; height: 12px; }}
QComboBox::down-arrow:on {{ image: url("{up}"); }}
QSpinBox {{ padding-right: 26px; }}
QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin: border; width: 24px; border: none;
    background: transparent; }}
QSpinBox::up-button {{ subcontrol-position: top right; margin-top: 3px; }}
QSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: 3px; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {p.card_hover}; border-radius: 4px; }}
QSpinBox::up-arrow {{ image: url("{up}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow {{ image: url("{down}"); width: 10px; height: 10px; }}
QSpinBox::up-arrow:disabled, QSpinBox::down-arrow:disabled {{ image: none; }}
QCheckBox {{ spacing: 8px; }}
QProgressBar {{ background: {p.border}; border: none; border-radius: 3px; height: 6px;
                text-align: center; max-height: 6px; }}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 3px; }}
QTableWidget, QTreeWidget, QListWidget, QListView {{ background: {p.card}; border: 1px solid {p.border};
    border-radius: 12px; gridline-color: {p.border}; alternate-background-color: {p.card_hover}; }}
QListView::item:selected, QTableWidget::item:selected, QListWidget::item:selected {{
    background: {p.accent}; color: {p.on_accent}; border-radius: 6px; }}
QHeaderView::section {{ background: {p.card}; border: none; border-bottom: 1px solid {p.border};
                        padding: 6px; font-weight: 600; }}
QScrollArea {{ border: none; background: transparent; }}
#DetailsFacts {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.border}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {p.subtext}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.border}; border-radius: 4px; min-width: 30px; }}
QToolTip {{ background: {p.card}; color: {p.text}; border: 1px solid {p.border}; padding: 4px; }}
QGroupBox {{ border: 1px solid {p.border}; border-radius: 12px; margin-top: 14px; padding: 12px;
             background: {p.card}; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; }}
QMenu {{ background: {p.card}; border: 1px solid {p.border}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background: {p.card_hover}; }}
"""


def apply(app, theme: str) -> Palette:
    p = resolve(theme)
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(p.window))
    pal.setColor(QPalette.ColorRole.Base, QColor(p.card))
    pal.setColor(QPalette.ColorRole.Text, QColor(p.text))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(p.text))
    pal.setColor(QPalette.ColorRole.Button, QColor(p.card))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(p.text))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(p.accent))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(p.on_accent))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(p.subtext))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet(p))
    return p
