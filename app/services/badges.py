"""'In backup' badges for the iCloud viewer.

Matches an iCloud item with a completed backup file of the same account by file name and
size. Name + size also covers the expected-path match (path ends in the name), so it is the
one rule. icloudpd's name-clash forms NAME-<size>.EXT and NAME_<id7>.EXT count too. A badge means "found in the
backup", nothing more; anything else is "not found", never an error.
"""

from __future__ import annotations

import base64
import ntpath


class BackupIndex:
    def __init__(self, pairs: set[tuple[str, int]]) -> None:
        self._pairs = pairs

    @classmethod
    def for_account(cls, media) -> "BackupIndex":
        """`media` is the account's scoped MediaRepository."""
        return cls(media.completed_name_sizes())

    def has(self, item) -> bool:
        name = item.filename.lower()
        if (name, item.size) in self._pairs:
            return True
        stem, ext = ntpath.splitext(name)
        if (f"{stem}-{item.size}{ext}", item.size) in self._pairs:
            return True
        # icloudpd's "original_with_id" policy: NAME_<first 7 of base64(asset id)>.EXT
        suffix = base64.b64encode(item.id.encode("utf-8")).decode("ascii")[:7].lower()
        return (f"{stem}_{suffix}{ext}", item.size) in self._pairs

    @staticmethod
    def key(local_path: str, size: int) -> tuple[str, int]:
        return ntpath.basename(local_path).lower(), int(size or 0)
