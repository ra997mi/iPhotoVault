"""Finds the icloudpd executable and checks its version.

Search order:
1. PHOTOVAULT_ICLOUDPD environment variable (an .exe, or a .py script run with
   the current Python - used by the test suite's simulated icloudpd);
2. the copy bundled by the installer: <PhotoVault folder>\\engine\\icloudpd.exe;
3. the icloudpd pip package installed next to PhotoVault (development);
4. icloudpd on PATH.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from app.security.icloudpd_guard import is_supported_version, parse_version

ENV_OVERRIDE = "PHOTOVAULT_ICLOUDPD"
EXE = "icloudpd.exe" if sys.platform == "win32" else "icloudpd"


class IcloudpdNotFound(FileNotFoundError):
    pass


@dataclass(frozen=True)
class IcloudpdInfo:
    command: tuple[str, ...]
    version: tuple[int, int, int] | None

    @property
    def supported(self) -> bool:
        return is_supported_version(self.version)

    @property
    def version_text(self) -> str:
        return ".".join(map(str, self.version)) if self.version else "unknown"


def _as_command(path: str) -> list[str]:
    if path.lower().endswith(".py"):
        return [sys.executable, path]
    return [path]


def app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def candidate_commands() -> list[list[str]]:
    out: list[list[str]] = []
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        return [_as_command(os.path.abspath(override))]   # icloudpd runs in another folder
    bases = [app_base_dir()]
    if getattr(sys, "_MEIPASS", None):          # PyInstaller puts data in _internal\
        bases.append(Path(sys._MEIPASS))
    for base in bases:
        for name in (EXE, "icloudpd"):
            bundled = base / "engine" / name
            if bundled.is_file():
                out.append([str(bundled)])
                break
    spec = importlib.util.find_spec("icloudpd")
    if spec and spec.submodule_search_locations:
        pkg_dir = Path(list(spec.submodule_search_locations)[0])
        for name in (EXE, "icloudpd"):
            if (pkg_dir / name).is_file():
                out.append([str(pkg_dir / name)])
                break
    found = shutil.which("icloudpd")
    if found:
        out.append([found])
    return out


def creation_flags() -> int:
    """Hide the console window icloudpd would otherwise open on Windows."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def locate(timeout: float = 60) -> IcloudpdInfo:
    for cmd in candidate_commands():
        try:
            result = subprocess.run([*cmd, "--version"], capture_output=True, text=True,
                                    timeout=timeout, creationflags=creation_flags(),
                                    encoding="utf-8", errors="replace")
        except (OSError, subprocess.TimeoutExpired):
            continue
        version = parse_version(result.stdout + result.stderr)
        if version:
            return IcloudpdInfo(tuple(cmd), version)
    raise IcloudpdNotFound(
        "The download engine (icloudpd) is missing. Reinstall iPhotoVault to restore it.")
