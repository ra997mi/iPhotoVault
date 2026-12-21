"""Starting the worker and GUI as separate processes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

DETACHED = (getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0))

WINDOWED_EXE = "PhotoVault.exe"     # installer/photovault.spec: console=False


def windowed_executable() -> str:
    """The installed program that opens no console window.
    photovault-cli.exe is a console program: a worker or window started from it would bring
    an empty console window (the installer runs it to register the startup task), so both
    always start from PhotoVault.exe beside it."""
    exe = Path(sys.executable)
    gui = exe.with_name(WINDOWED_EXE)
    return str(gui) if gui.is_file() else str(exe)


def _base() -> list[str]:
    if getattr(sys, "frozen", False):
        return [windowed_executable()]
    return [sys.executable, "-m", "app.main"]


def worker_argv(extra: list[str] | None = None) -> list[str]:
    return _base() + ["--worker"] + (extra or [])


def gui_argv() -> list[str]:
    return _base() + ["--gui"]


def spawn(argv: list[str]) -> subprocess.Popen:
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = DETACHED
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)


def ensure_worker_running(client) -> bool:
    """Start the background worker if its heartbeat is missing. Returns True if started."""
    if client.is_alive():
        return False
    spawn(worker_argv())
    return True
