"""Is the backup complete? The one answer that Home, the family table, the tray and --status show.

It is worked out from the records and never from what the last run hoped to do: a photo that
is missing, unreadable or not delivered by iCloud always shows."""

from __future__ import annotations

from dataclasses import dataclass

from app.database.repositories import MediaRepository, SyncRepository


@dataclass(frozen=True)
class Health:
    kind: str                  # good, warn, idle (nothing backed up yet)
    text: str
    hint: str = ""
    missing: int = 0           # recorded once, not in the backup folder now
    can_forget: bool = False   # a full scan could not bring the missing files back


def plural(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def _verb(n: int) -> str:
    return "is" if n == 1 else "are"


def backup_health(media: MediaRepository, sync: SyncRepository) -> Health:
    """Both repositories scoped to the same account."""
    missing = media.count_missing()
    gap = sync.has_gap()
    if missing and gap:
        return Health("warn", f"{plural(missing, 'file')} {_verb(missing)} not in the backup folder yet",
                      "The next backup looks for everything that is missing.", missing)
    if missing:
        return Health("warn", f"{plural(missing, 'file')} {_verb(missing)} missing",
                      "They were backed up, but are no longer in the backup folder, and are "
                      "downloaded again only if they are still in iCloud.", missing, can_forget=True)
    if gap:
        if sync.last_backup_left_files():
            return Health("warn", "Some files could not be downloaded",
                          "They are tried again automatically. Activity shows which.")
        return Health("warn", "Last backup did not finish")
    if sync.last_successful() is None:
        return Health("idle", "No backup yet")
    if n := sync.unavailable_items():
        return Health("warn", f"{plural(n, 'item')} could not be saved",
                      "iCloud has no complete file for them. Activity shows which.")
    if n := sync.unreadable_files():
        return Health("warn", f"{plural(n, 'file')} could not be checked",
                      "They could not be read. Activity shows which.")
    return Health("good", "Your photos are backed up")
