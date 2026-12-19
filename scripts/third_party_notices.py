"""Write THIRD_PARTY_NOTICES.txt: the open-source parts iPhotoVault ships and their licenses.

Run after changing requirements.txt:   python scripts/third_party_notices.py
tests/test_notices.py fails while the file is out of date.

Python packages are read from the installed packages (the runtime requirements and what they
need), with the license files they ship. Qt, FFmpeg, libheif/libde265, Python and the bundled
icloudpd engine are described here, followed by the full GNU license texts.
"""

from __future__ import annotations

import importlib.metadata as md
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "THIRD_PARTY_NOTICES.txt"
GNU = ROOT / "installer" / "licenses"
LINE = "=" * 78
QT_PACKAGES = {"pyside6-essentials", "pyside6-addons", "shiboken6"}   # described by hand below


def _key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def runtime_requirements() -> list[str]:
    names = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if line:
            names.append(re.split(r"[ ;<>=!~\[]", line)[0])
    return names


def closure(names: list[str]) -> dict[str, md.Distribution]:
    """The packages and everything they need on Windows (extras left out)."""
    seen: dict[str, md.Distribution] = {}
    todo = list(names)
    while todo:
        name = todo.pop()
        if _key(name) in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        seen[_key(name)] = dist
        for req in dist.requires or []:
            marker = req.split(";", 1)[1] if ";" in req else ""
            if "extra ==" in marker:
                continue
            if "sys_platform" in marker and "win32" not in marker and "!=" not in marker:
                continue
            todo.append(re.split(r"[ ;<>=!~\[(]", req)[0])
    return seen


def _license_name(dist: md.Distribution) -> str:
    m = dist.metadata
    text = m.get("License-Expression") or ""
    if not text:
        lic = (m.get("License") or "").strip()
        text = lic if lic and "\n" not in lic and len(lic) < 60 else ""
    if not text:
        text = next((c.split("::")[-1].strip() for c in m.get_all("Classifier") or []
                     if c.startswith("License ::") and "OSI Approved" != c.split("::")[-1].strip()), "")
    return text or "see the license text below"


def _license_files(dist: md.Distribution) -> list[str]:
    out = []
    for f in sorted(dist.files or [], key=str):
        s = str(f)
        if ".dist-info" in s and re.search(r"(LICEN[CS]E|COPYING|NOTICE)", Path(s).name, re.I):
            if "Qt-Commercial" in s:
                continue
            out.append(f.locate().read_text(encoding="utf-8", errors="replace").strip())
    return out


def _qt_ffmpeg_dlls() -> str:
    try:
        import PySide6
        folder = Path(PySide6.__file__).parent
        names = sorted(p.name for p in folder.glob("*.dll")
                       if re.match(r"(avcodec|avformat|avutil|swresample|swscale)-\d+\.dll", p.name))
        return ", ".join(names) or "avcodec, avformat, avutil, swresample, swscale"
    except Exception:
        return "avcodec, avformat, avutil, swresample, swscale"


def _python_license() -> str:
    path = Path(sys.base_prefix) / "LICENSE.txt"
    return path.read_text(encoding="utf-8", errors="replace").strip() if path.exists() else (
        "Python Software Foundation License Version 2: https://docs.python.org/3/license.html")


def build() -> str:
    dists = closure(runtime_requirements())
    qt = dists.get("pyside6-essentials")
    qt_version = qt.version if qt else "6"
    py = f"{sys.version_info.major}.{sys.version_info.minor}"
    parts = [f"""iPhotoVault - open-source components
{LINE}

iPhotoVault itself is MIT-licensed (see LICENSE). It is built from the free, open-source
components below. Each keeps its own license; the full texts are at the end of this file.
Nothing here costs money or needs registration.

LGPL components (Qt, FFmpeg, libheif, libde265) are shipped as separate library files
(.dll) in the program folder, so they can be replaced with other compatible builds.
Their source code is available from the addresses given.

{LINE}
Qt for Python (PySide6, Shiboken6) {qt_version} and the Qt {qt_version} libraries
  License: GNU LGPL version 3 (LGPL-3.0-only)
  Copyright (C) The Qt Company Ltd. and other contributors
  Source: https://download.qt.io/official_releases/QtForPython/
          https://download.qt.io/official_releases/qt/

FFmpeg libraries (used by Qt Multimedia for video playback)
  Files: {_qt_ffmpeg_dlls()}
  License: GNU LGPL version 2.1 or later (LGPL-2.1-or-later)
  Copyright (C) the FFmpeg developers
  Source: https://ffmpeg.org/download.html

libheif and libde265 (HEIC photo decoding, shipped with pi-heif)
  License: GNU LGPL version 3 (LGPL-3.0)
  Copyright (C) struktur AG, Dirk Farin and contributors
  Source: https://github.com/strukturag/libheif  https://github.com/strukturag/libde265

Python {py} runtime
  License: Python Software Foundation License (PSF-2.0); text below.

icloudpd (download engine, bundled as engine\\icloudpd.exe) and pyicloud
  License: MIT. The engine contains its own copy of Python and its packages.
  Source: https://github.com/icloud-photos-downloader/icloud_photos_downloader
  iPhotoVault also includes pyicloud_ipd and foundation from icloudpd v1.36.2
  (app/vendor), under the same MIT license.
"""]
    for key in sorted(dists):
        if key in QT_PACKAGES:
            continue
        d = dists[key]
        parts.append(f"{LINE}\n{d.metadata['Name']} {d.version}\n  License: {_license_name(d)}\n")
        for text in _license_files(d):
            parts.append(text + "\n")
    parts.append(f"{LINE}\nPython {py} license\n{LINE}\n{_python_license()}\n")
    for name, title in (("lgpl-3.0.txt", "GNU LGPL version 3"), ("gpl-3.0.txt", "GNU GPL version 3 "
                        "(the LGPL version 3 adds to it)"), ("lgpl-2.1.txt", "GNU LGPL version 2.1")):
        text = (GNU / name).read_text(encoding="utf-8").replace("\r\n", "\n").strip("\n")
        parts.append(f"{LINE}\n{title}\n{LINE}\n{text}\n")
    return "\n".join(parts)


def main() -> None:
    OUT.write_text(build(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
