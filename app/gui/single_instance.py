"""One window at a time. A second start asks the open window to come forward through the
database (the GUI and the worker share only SQLite: no ports, no pipes) and then exits."""

from __future__ import annotations

from PySide6.QtCore import QLockFile

from app.database.connection import utc_now

SHOW_WINDOW = "show_window"      # worker_state key: when another start asked for the window


class GuiLock:
    def __init__(self, paths) -> None:
        self._lock = QLockFile(str(paths.root / "window.lock"))

    def acquire(self) -> bool:
        """False when a window is already open (a lock left by a crashed window is taken over)."""
        return self._lock.tryLock(200)

    def release(self) -> None:
        self._lock.unlock()


def request_window(db) -> None:
    with db.transaction() as c:
        c.execute("INSERT INTO worker_state(key, value, updated_at) VALUES (?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                  (SHOW_WINDOW, f'"{utc_now()}"', utc_now()))
