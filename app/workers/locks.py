"""Cross-process file locks (Windows: msvcrt.locking, elsewhere: fcntl.flock).

Used for:
- the single background-worker instance lock;
- the iCloud session lock, so a sign-in in the GUI and a sync in the worker never
  use icloudpd's session files at the same time.
The OS releases these locks automatically if a process crashes.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path


class LockTimeout(TimeoutError):
    pass


class FileLock:
    """Held by one thread at a time. A second acquire() by the holding thread returns True;
    another thread waits, as another process would (one object may be shared by a
    sign-in thread and a session-check thread)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._fh = None
        self._owner: int | None = None
        self._threads = threading.Lock()   # which thread of this process holds the object

    @property
    def held(self) -> bool:
        return self._fh is not None

    def acquire(self, timeout: float = 0.0, poll: float = 0.1) -> bool:
        me = threading.get_ident()
        if self._owner == me:
            return True
        deadline = time.monotonic() + timeout
        if not self._threads.acquire(timeout=max(0.0, timeout)):
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self.path, "a+b")
        except BaseException:
            self._threads.release()
            raise
        while True:
            try:
                self._lock(fh)
                fh.seek(0)
                fh.truncate()
                fh.write(str(os.getpid()).encode())
                fh.flush()
                self._fh, self._owner = fh, me
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    fh.close()
                    self._threads.release()
                    return False
                time.sleep(poll)

    def release(self) -> None:
        """Only the holding thread releases; from any other thread this does nothing."""
        if self._fh is None or self._owner != threading.get_ident():
            return
        fh, self._fh, self._owner = self._fh, None, None
        try:
            self._unlock(fh)
        finally:
            fh.close()
            self._threads.release()

    def __enter__(self) -> "FileLock":
        if not self.acquire(timeout=30):
            raise LockTimeout(f"Could not lock {self.path.name}")
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()

    if sys.platform == "win32":  # pragma: no cover - Windows CI
        @staticmethod
        def _lock(fh) -> None:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)

        @staticmethod
        def _unlock(fh) -> None:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        @staticmethod
        def _lock(fh) -> None:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        @staticmethod
        def _unlock(fh) -> None:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
