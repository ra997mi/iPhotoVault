"""Build assets/icons/photovault.ico (and the 256 px .png) from app/gui/icons.draw_icon.

Each size is drawn on its own (small sizes are simpler), not scaled down from 256 px.
Run after changing the drawing:  python scripts/make_icon.py
"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _png(size: int):
    from PIL import Image
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from app.gui.icons import draw_icon
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    draw_icon(size).save(buf, "PNG")
    buf.close()
    return Image.open(io.BytesIO(bytes(data))).convert("RGBA")


def build(ico: Path, png: Path) -> None:
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])   # noqa: F841 (needed for painting)
    images = {size: _png(size) for size in SIZES}
    ico.parent.mkdir(parents=True, exist_ok=True)
    images[256].save(ico, format="ICO", sizes=[(s, s) for s in SIZES],
                     append_images=[images[s] for s in SIZES if s != 256])
    images[256].save(png, format="PNG")


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    icons = ROOT / "assets" / "icons"
    build(icons / "photovault.ico", icons / "photovault.png")
    print(f"Wrote {icons / 'photovault.ico'} ({', '.join(str(s) for s in SIZES)} px)")
