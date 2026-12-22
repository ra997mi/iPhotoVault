"""Which notifications the result of a backup needs. Sending them, naming the account and not
repeating a problem stay with the worker and its FilteredNotifier."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.notifications.notifier import Kind
from app.services.errors import MESSAGES, Outcome
from app.services.sync_engine import SyncMode, SyncResult

BACKUPS = (SyncMode.INCREMENTAL, SyncMode.FULL, SyncMode.RETRY_FAILED, SyncMode.RESCAN)


@dataclass
class ResultNews:
    solved: list[Kind] = field(default_factory=list)      # problems that are over
    notices: list[tuple[Kind, str, str]] = field(default_factory=list)      # kind, title, text


def news_of(res: SyncResult, *, drive_was_gone: bool) -> ResultNews:
    news, o = ResultNews(), res.outcome
    say = news.notices
    if o in (Outcome.AUTH_REQUIRED, Outcome.AUTH_FAILED):
        say.append((Kind.AUTH_EXPIRED, "iCloud sign-in needed", res.message))
        return news
    if o == Outcome.DESTINATION_UNAVAILABLE:
        say.append((Kind.DESTINATION_UNAVAILABLE, "Backup drive not available", res.message))
        return news
    if drive_was_gone:
        news.solved.append(Kind.DESTINATION_UNAVAILABLE)
        say.append((Kind.RESUMED, "Backup resumed", "The backup drive is available again."))
    if o == Outcome.OFFLINE:
        say.append((Kind.OFFLINE, "Internet connection lost", res.message))
        return news

    if o == Outcome.DISK_FULL:
        say.append((Kind.STORAGE_LOW, "Backup drive almost full", MESSAGES[o]))
    elif res.low_space:
        say.append((Kind.STORAGE_LOW, "Backup drive almost full",
                    "Less space is left on the backup drive than your warning level."))
    else:
        news.solved.append(Kind.STORAGE_LOW)
    if o in (Outcome.PERMISSION_DENIED, Outcome.ENGINE_MISSING):
        say.append((Kind.DOWNLOAD_FAILED, "Backup could not run", res.message))
    elif o in (Outcome.PARTIAL, Outcome.FAILED, Outcome.STALLED):
        say.append((Kind.DOWNLOAD_FAILED, "Some downloads failed", res.message))
    elif o == Outcome.SUCCESS:
        news.solved.append(Kind.DOWNLOAD_FAILED)
    if res.new_media and res.mode in BACKUPS:
        say.append((Kind.NEW_MEDIA, "New photos backed up",
                    f"{res.new_media} new photo(s) and video(s) saved."))
    if o in (Outcome.SUCCESS, Outcome.PARTIAL) and res.files_downloaded:
        complete = o == Outcome.SUCCESS and res.message == MESSAGES[Outcome.SUCCESS]
        say.append((Kind.BACKUP_COMPLETED, "Backup complete" if complete else "Backup finished",
                    f"{res.files_downloaded} file(s) downloaded." + ("" if complete else
                                                                     f" {res.message}")))
    return news
