"""What the records say about one account's library: the numbers Home shows."""

from __future__ import annotations

from dataclasses import dataclass

from app.database.repositories import MediaRepository, SyncRepository, records_marker
from app.services.health import Health, backup_health


@dataclass(frozen=True)
class LibraryNumbers:
    by_type: dict[str, int]          # completed files only
    bytes_stored: int
    health: Health
    last_backup: str | None          # when the last backup that looked in iCloud ended
    waiting_since: str | None        # see overdue()


def library_numbers(db, account_id: int | None) -> LibraryNumbers:
    media, sync = MediaRepository(db, account_id), SyncRepository(db, account_id)
    last = sync.last_successful()
    return LibraryNumbers(media.completed_counts_by_type(), media.total_bytes_stored(),
                          backup_health(media, sync), last["completed_at"] if last else None,
                          sync.waiting_since())


class NumbersCache(dict):
    """account id -> LibraryNumbers, counted again only after the records changed."""

    def __init__(self, db) -> None:
        super().__init__()
        self.db = db
        self._marker = None

    def current(self) -> "NumbersCache":
        marker = records_marker(self.db)
        if marker != self._marker:
            self.clear()
            self._marker = marker
        return self

    def __missing__(self, account_id: int | None) -> LibraryNumbers:
        self[account_id] = library_numbers(self.db, account_id)
        return self[account_id]
