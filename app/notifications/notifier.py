"""Notifications: what to tell the user, filtered by their preferences.

The worker raises notifications through a Notifier. On Windows the tray process
shows them as native Windows notifications (see notifications/tray.py); without a
desktop session they are only logged. Each "problem" notification is sent once
per episode, not every 30 minutes.
"""

from __future__ import annotations

import enum
import logging
import threading
from typing import Callable, Protocol

log = logging.getLogger(__name__)


class Kind(str, enum.Enum):
    BACKUP_COMPLETED = "backup_completed"
    NEW_MEDIA = "new_media"
    AUTH_EXPIRED = "auth_expired"
    DOWNLOAD_FAILED = "download_failed"
    STORAGE_LOW = "storage_low"
    DESTINATION_UNAVAILABLE = "destination_unavailable"
    OFFLINE = "offline"
    BACKUP_OVERDUE = "backup_overdue"
    RESUMED = "resumed"
    UPDATE_AVAILABLE = "update_available"   # also "update not installed"


PROBLEMS = {Kind.AUTH_EXPIRED, Kind.DOWNLOAD_FAILED, Kind.STORAGE_LOW,
            Kind.DESTINATION_UNAVAILABLE, Kind.OFFLINE, Kind.BACKUP_OVERDUE}


class Notifier(Protocol):
    def notify(self, kind: Kind, title: str, message: str) -> None: ...


class LogNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[Kind, str, str]] = []

    def notify(self, kind: Kind, title: str, message: str) -> None:
        self.sent.append((kind, title, message))
        log.info("Notification [%s] %s: %s", kind.value, title, message)


class FilteredNotifier:
    """Applies the user's notification settings and de-duplicates problem alerts."""

    def __init__(self, target: Notifier, settings_provider: Callable[[], object]) -> None:
        self.target = target
        self.settings_provider = settings_provider
        self._active_problems: set[Kind] = set()
        self._lock = threading.Lock()

    def allowed(self, kind: Kind) -> bool:
        s = self.settings_provider()
        if not s.notifications_enabled:
            return False
        if kind == Kind.BACKUP_COMPLETED:
            return s.notify_backup_completed
        if kind == Kind.NEW_MEDIA:
            return s.notify_new_media
        if kind == Kind.UPDATE_AVAILABLE:
            return True
        return s.notify_problems

    def notify(self, kind: Kind, title: str, message: str) -> None:
        with self._lock:
            if kind in PROBLEMS:
                if kind in self._active_problems:
                    return
                self._active_problems.add(kind)
        if self.allowed(kind):
            try:
                self.target.notify(kind, title, message)
            except Exception:
                log.exception("Could not show notification")

    def reported(self, kind: Kind) -> bool:
        """The user was told about this problem and it is not over yet."""
        with self._lock:
            return kind in self._active_problems

    def resolve(self, kind: Kind) -> bool:
        """Problem fixed; returns True if it had been reported (so 'resumed' can be sent)."""
        with self._lock:
            if kind in self._active_problems:
                self._active_problems.discard(kind)
                return True
            return False
