"""Starting the worker and GUI as separate processes."""

from __future__ import annotations

import subprocess
import sys

DETACHED = (getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _base() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable]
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
