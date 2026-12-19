"""Version details for the .exe files (right-click > Properties > Details), used by
photovault.spec. The version comes from app/__init__.py."""

from __future__ import annotations

import re
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct,
                                                 StringTable, VarFileInfo, VarStruct,
                                                 VSVersionInfo)

ROOT = Path(__file__).resolve().parents[1]


def app_version() -> str:
    text = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def make_version_info(description: str, original_filename: str) -> VSVersionInfo:
    version = app_version()
    nums = (tuple(int(n) for n in re.findall(r"\d+", version)) + (0, 0, 0, 0))[:4]
    strings = [
        StringStruct("CompanyName", "iPhotoVault"),
        StringStruct("FileDescription", description),
        StringStruct("FileVersion", version),
        StringStruct("InternalName", original_filename.rsplit(".", 1)[0]),
        StringStruct("LegalCopyright", "Copyright (C) 2026 iPhotoVault. MIT License."),
        StringStruct("OriginalFilename", original_filename),
        StringStruct("ProductName", "iPhotoVault"),
        StringStruct("ProductVersion", version),
    ]
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums, mask=0x3F, flags=0x0, OS=0x40004,
                          fileType=0x1, subtype=0x0, date=(0, 0)),
        kids=[StringFileInfo([StringTable("040904B0", strings)]),
              VarFileInfo([VarStruct("Translation", [0x0409, 1200])])])
