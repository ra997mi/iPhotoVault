"""What the records say about one account's library: the numbers Home shows."""

from __future__ import annotations

from dataclasses import dataclass

from app.database.repositories import MediaRepository, SyncRepository
from app.services.health import Health, backup_health


@dataclass(frozen=True)
class LibraryNumbers:
    by_type: dict[str, int]          # completed files only
    bytes_stored: int
    health: Health
    last_backup: str | None          # when the last backup that looked in iCloud ended


def library_numbers(db, account_id: int | None) -> LibraryNumbers:
    media, sync = MediaRepository(db, account_id), SyncRepository(db, account_id)
    last = sync.last_successful()
    return LibraryNumbers(media.completed_counts_by_type(), media.total_bytes_stored(),
                          backup_health(media, sync), last["completed_at"] if last else None)
