"""The app icon: a photo with a green shield. Drawn in code; the .ico is built from the same
drawing, one picture per size."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def colour_at(pm, x, y):
    c = pm.toImage().pixelColor(x, y)
    return c.red(), c.green(), c.blue(), c.alpha()


def test_icon_draws_at_every_size(qapp):
    from app.gui.icons import draw_icon
    for size in ICO_SIZES:
        pm = draw_icon(size)
        assert (pm.width(), pm.height()) == (size, size)
        assert colour_at(pm, 0, 0)[3] == 0                    # transparent corners
        assert colour_at(pm, size // 2, size // 5)[3] == 255   # solid inside


def test_icon_has_the_green_tick(qapp):
    from app.gui.icons import draw_icon
    pm = draw_icon(256)
    r, g, b, _ = colour_at(pm, 196, 158)                       # inside the shield
    assert g > 150 and r < 100                                 # green


def test_ico_file_has_every_size():
    from PIL import Image
    from app.gui.icons import ICON_FILE
    with Image.open(ICON_FILE) as im:
        sizes = {s[0] for s in im.info["sizes"]}
    assert set(ICO_SIZES) <= sizes


def test_ico_matches_the_drawing(qapp, tmp_path):
    """The committed .ico is rebuilt from draw_icon: run `python scripts/make_icon.py` after
    changing the drawing."""
    from PIL import Image, ImageChops
    from app.gui.icons import ICON_FILE
    from scripts.make_icon import build
    fresh = tmp_path / "fresh.ico"
    build(fresh, tmp_path / "fresh.png")
    for size in (16, 32, 256):
        with Image.open(ICON_FILE) as a, Image.open(fresh) as b:
            a.size, b.size = (size, size), (size, size)
            diff = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA")).getbbox()
        assert diff is None, f"{size} px differs: run python scripts/make_icon.py"
