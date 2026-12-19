# PyInstaller spec: builds dist\PhotoVault\ with two programs sharing one runtime:
#   PhotoVault.exe       - desktop window and background worker (no console)
#   photovault-cli.exe   - command line tools (status, sign-in in a console, troubleshooting)
# and the icloudpd engine in dist\PhotoVault\engine\icloudpd.exe.
# Run through scripts\build_windows.ps1, which fetches and verifies the engine first.
import fnmatch
import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
ENGINE = ROOT / "build" / "engine" / ("icloudpd.exe" if os.name == "nt" else "icloudpd")
ICON = str(ROOT / "assets" / "icons" / "photovault.ico")
sys.path.insert(0, SPECPATH)
from version_info import make_version_info  # noqa: E402

hidden = [
    "keyring.backends.Windows", "keyring.backends.chainer", "keyring.backends.fail",
    "pi_heif", "PySide6.QtSvg",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",   # iCloud page: video playback
]
excludes = ["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQml",
            "PySide6.QtQuick", "PySide6.Qt3DCore", "PySide6.QtPdf",
            "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtBluetooth",
            "PySide6.QtPositioning", "PySide6.QtLocation", "PySide6.QtSensors", "pytest"]
USER_DOCS = ("USER_GUIDE.md", "TROUBLESHOOTING.md", "LIMITATIONS.md", "SECURITY.md")
datas = [(str(ROOT / "assets"), "assets"), (str(ROOT / "app" / "vendor" / "LICENSE"), "app/vendor"),
         *[(str(ROOT / "docs" / d), "docs") for d in USER_DOCS], (str(ROOT / "CHANGELOG.md"), "."),
         (str(ROOT / "THIRD_PARTY_NOTICES.txt"), "."),
         (str(ROOT / "LICENSE"), ".")]
binaries = [(str(ENGINE), "engine")] if ENGINE.exists() else []

a = Analysis([str(ROOT / "app" / "main.py")], pathex=[str(ROOT)], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=excludes, noarchive=False)

# Files PyInstaller collects that the app never loads (about 50 MB unpacked):
# - Qt Quick/QML/OpenGL come only with the touch-screen virtual keyboard plugin;
# - opengl32sw.dll is a software OpenGL fallback (widgets don't use OpenGL; Qt video on
#   Windows draws with Direct3D, which has its own software fallback);
# - Qt's own translations (the app is English only) and the Direct2D platform plugin;
# - Pillow's AVIF codec (iPhones don't make AVIF; such a file would get a placeholder tile).
DROP = ("opengl32sw.dll", "qt6quick*.dll", "qt6qml*.dll", "qt6opengl.dll",
        "qt6virtualkeyboard*.dll", "qtvirtualkeyboardplugin.dll", "qdirect2d.dll",
        "_avif.*.pyd")
DROP_DIRS = ("pyside6/translations/",)


def kept(entry):
    dest = entry[0].replace("\\", "/").lower()
    name = dest.rsplit("/", 1)[-1]
    return not (any(fnmatch.fnmatch(name, p) for p in DROP)
                or any(dest.startswith(d) for d in DROP_DIRS))


a.binaries = [e for e in a.binaries if kept(e)]
a.datas = [e for e in a.datas if kept(e)]
pyz = PYZ(a.pure)

gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="PhotoVault", console=False,
          icon=ICON, upx=False, version=make_version_info("iPhotoVault", "PhotoVault.exe"))
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="photovault-cli", console=True,
          icon=ICON, upx=False,
          version=make_version_info("iPhotoVault command line", "photovault-cli.exe"))
coll = COLLECT(gui, cli, a.binaries, a.datas, name="PhotoVault", upx=False)
