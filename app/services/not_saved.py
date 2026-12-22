"""Which photos are not in the backup, and why, in words for the user.

Worked out from the records of missing files and from the events of the backups since the last
complete scan. icloudpd names the file in its messages, sometimes with its whole path."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.database.repositories import (UNAVAILABLE_PREFIX, UNREADABLE_PREFIX, MediaRepository,
                                       SyncRepository)

NO_NAME = "(no name)"
NOT_IN_ICLOUD = "iCloud has no complete file for it."
AGAIN = " It is tried again automatically."
GAVE_UP = "The download failed." + AGAIN
CONNECTION = "The connection to iCloud was lost." + AGAIN
CUT_OFF = "The download was cut off." + AGAIN

# What icloudpd 1.36.2 and the file check write about one file; group 1 is its name or path.
_REASONS = [(re.compile(pattern), why) for pattern, why in (
    (r"^Could not download all of (.+) \(\d+ of ", CUT_OFF),
    (r"^Could not download (.+)\. Please try again later", GAVE_UP),
    (r"^Error downloading (.+), retrying after", GAVE_UP),
    (r"^Could not find URL to download (.+) for size ", "iCloud gave no download link." + AGAIN),
    (r"^Could not connect to iCloud to download (.+?): ", CONNECTION),
    (r"^Connection lost while downloading (.+?): ", CONNECTION),
    (r"^(.+) has \d+ bytes, but iCloud says", CUT_OFF),
    (r"^Got (.+) from byte ", CUT_OFF),
    (r"^IOError while writing file to (.+?): ", "It could not be written to the backup drive." + AGAIN),
    (r"^Could not create folder (.+)", "This folder could not be created, so its photos are missing." + AGAIN),
    (r"^(.+) is damaged but could not be moved", "It is damaged and could not be moved to Quarantine. "
                                                 "Is it open in another program?"),
    (rf"^{UNAVAILABLE_PREFIX}.*size does not exist for (.+)\. Skipping", NOT_IN_ICLOUD),
    (rf"^{UNAVAILABLE_PREFIX}()", NOT_IN_ICLOUD),
    (rf"^{UNREADABLE_PREFIX}(.+)", "It could not be read, so it was not checked."),
)]


@dataclass(frozen=True)
class NotSaved:
    name: str
    why: str


def _file_name(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def describe(message: str) -> NotSaved | None:
    """None: the message is not about one file."""
    for pattern, why in _REASONS:
        if m := pattern.match(message):
            return NotSaved(_file_name(m.group(1)) or NO_NAME, why)
    return None


def not_saved(media: MediaRepository, sync: SyncRepository) -> list[NotSaved]:
    """Both repositories scoped to the same account. Every file once, with the best reason."""
    missing = {}
    for row in media.not_completed():
        missing[row["local_path"] or row["filename"]] = row["last_error"] or "Not in the backup folder."
    told: dict[str, NotSaved] = {}
    events = sync.file_problems()
    saved = media.saved_since(events[0]["created_at"]) if events else {}
    for event in events:
        item = describe(event["message"])
        if item is None:
            continue
        if item.why.endswith(AGAIN) and saved.get(item.name.lower(), "") >= event["created_at"]:
            continue             # a later try saved it
        # icloudpd says why a file failed, and then that it gave up: keep the first
        if item.name not in told or told[item.name].why == GAVE_UP:
            told[item.name] = item
    out = []
    for path, reason in missing.items():
        again = told.pop(_file_name(path), None)
        out.append(NotSaved(path, again.why if again else reason))
    return out + list(told.values())
