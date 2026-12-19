"""Path checks: is a path inside a folder, and is a path absolute (Windows rules on
every platform, so tests elsewhere exercise the same logic)."""

from __future__ import annotations

import os
import sys
from pathlib import Path, PureWindowsPath


def is_within(root: Path, path: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def is_absolute_any(path: str) -> bool:
    """True for absolute Windows paths (C:\\x, \\\\server\\share) and, off Windows, POSIX paths."""
    w = PureWindowsPath(path)
    if w.drive and w.root:
        return True
    if path.startswith("\\\\"):
        return True
    return sys.platform != "win32" and os.path.isabs(path)


