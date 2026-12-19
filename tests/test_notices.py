"""Open-source license notices shipped with the app (free; required by LGPL and others)."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOTICES = ROOT / "THIRD_PARTY_NOTICES.txt"


def test_notices_are_up_to_date():
    """Regenerate with: python scripts/third_party_notices.py"""
    from scripts.third_party_notices import build
    assert NOTICES.exists(), "run python scripts/third_party_notices.py"
    assert NOTICES.read_text(encoding="utf-8") == build()


def test_notices_cover_every_shipped_part():
    text = NOTICES.read_text(encoding="utf-8")
    plain = text.lower().replace("_", "-")
    for name in ("Qt for Python (PySide6", "FFmpeg", "libheif", "libde265", "Python 3.",
                 "icloudpd", "pyicloud", "Pillow", "keyring", "requests", "pi-heif"):
        assert name.lower() in plain, name
    flat = " ".join(text.split())
    assert "GNU LESSER GENERAL PUBLIC LICENSE Version 3, 29 June 2007" in flat
    assert "GNU GENERAL PUBLIC LICENSE Version 3, 29 June 2007" in flat
    assert "GNU LESSER GENERAL PUBLIC LICENSE Version 2.1, February 1999" in flat


def test_installer_ships_the_notices():
    spec = (ROOT / "installer" / "photovault.spec").read_text(encoding="utf-8")
    assert '"THIRD_PARTY_NOTICES.txt"' in spec


pytest.importorskip("PySide6")
from tests.test_gui import gctx, window  # noqa: E402,F401


def test_about_page_opens_the_notices(gctx, window, monkeypatch):
    opened = []
    monkeypatch.setattr("app.gui.pages.other.open_path", opened.append)
    win = window()
    win.go("about")
    win.pages["about"].licenses_button.click()
    assert opened == [str(NOTICES)]


def test_exe_version_details():
    pytest.importorskip("PyInstaller")
    import sys
    sys.path.insert(0, str(ROOT / "installer"))
    try:
        from version_info import make_version_info
    finally:
        sys.path.remove(str(ROOT / "installer"))
    from app import __version__
    info = str(make_version_info("iPhotoVault", "PhotoVault.exe"))
    for text in ("iPhotoVault", "PhotoVault.exe", __version__, "Copyright"):
        assert text in info, text
    filevers = "filevers=(" + ",".join([*__version__.split("."), "0"]) + ")"
    assert filevers in info.replace(" ", "")
    spec = (ROOT / "installer" / "photovault.spec").read_text(encoding="utf-8")
    assert spec.count("version=make_version_info(") == 2
