"""Keep the code free of unused imports and variables (ruff, a developer tool)."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_no_unused_imports_or_variables():
    pytest.importorskip("ruff")
    r = subprocess.run([sys.executable, "-m", "ruff", "check", "app", "scripts", "tests",
                        "--exclude", "app/vendor", "--select", "F401,F841", "--quiet"],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_no_gpl_heic_encoder_is_shipped():
    """pillow-heif's wheels bundle libx265 (GPL). The app only reads HEIC, so it uses the
    decode-only pi-heif, whose libraries (libheif, libde265) are LGPL."""
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    spec = (ROOT / "installer" / "photovault.spec").read_text(encoding="utf-8")
    assert "pillow-heif" not in reqs and "pi-heif" in reqs
    assert "pillow_heif" not in spec
    for name in ("thumbnails.py",):
        assert "pillow_heif" not in (ROOT / "app" / "gui" / name).read_text(encoding="utf-8")
    assert "pillow_heif" not in (ROOT / "app" / "services" / "devices.py").read_text(encoding="utf-8")


def test_heic_photos_still_make_thumbnails(tmp_path):
    from app.gui.thumbnails import make_thumbnail
    dest = tmp_path / "t.jpg"
    info = make_thumbnail(ROOT / "tests" / "data" / "sample.heic", dest, "photo")
    assert dest.exists() and dest.stat().st_size > 0
    assert (info.get("width"), info.get("height")) == (64, 48)
