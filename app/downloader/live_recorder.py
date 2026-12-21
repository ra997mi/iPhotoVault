"""Live recorder: verifies and records files while icloudpd is still downloading.

icloudpd reports "Downloaded <path>" for each finished file. The sync engine hands those
paths to this recorder, which runs in its own thread with its own database connection, so
reading icloudpd's output never waits for hashing. Each file gets the same checks as in
the library indexer (format check + SHA-256) before it is recorded as completed, and so
appears in the app while the backup is still running.

The recorder only adds records. Anything unusual - a damaged file, a file that differs
from its existing record, a shortened path that cannot be rebuilt - is left to the full index after the
download, which quarantines and reports as before.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from pathlib import Path
from typing import Callable

from app.database.connection import Database
from app.database.repositories import MediaRepository
from app.downloader.indexer import make_record
from app.storage.atomic import flush_to_disk
from app.storage.hashing import sha256_file
from app.storage.layout import LibraryLayout, _is_inside
from app.storage.verify import looks_valid

log = logging.getLogger(__name__)

_STOP = object()


class LiveRecorder:
    def __init__(self, database_file: Path, layout: LibraryLayout, account_id: int,
                 cancel: threading.Event | None = None) -> None:
        self.database_file = Path(database_file)
        self.layout = layout
        self.account_id = account_id
        self.cancel = cancel or threading.Event()
        self.recorded = 0
        self.on_recorded: Callable[[], None] | None = None
        self._queue: queue.Queue = queue.Queue()
        self.thread = threading.Thread(target=self._run, name="live-recorder", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def add(self, path: str | Path) -> None:
        """Queue a file icloudpd has finished (path as icloudpd printed it). Never blocks."""
        self._queue.put(str(path))

    def close(self, timeout: float = 10.0) -> None:
        """Finish the queued files (unless cancelled) and stop the thread."""
        self._queue.put(_STOP)
        if self.thread.is_alive():
            self.thread.join(timeout)

    def _run(self) -> None:
        db = Database(self.database_file)
        try:
            media = MediaRepository(db, self.account_id)
            while True:
                path = self._queue.get()
                if path is _STOP or self.cancel.is_set():
                    return
                try:
                    path = self.expand(path)
                    if path is not None and self._record(media, path):
                        self.recorded += 1
                        if self.on_recorded:
                            self.on_recorded()
                except InterruptedError:
                    return
                except Exception as exc:   # the full index will deal with this file
                    log.warning("Live check skipped a file: %s", type(exc).__name__)
        finally:
            db.close()

    def expand(self, shown: str) -> Path | None:
        """The real path for one of icloudpd's "Downloaded" paths.

        icloudpd shortens paths over 96 characters to "<start>...<end>". The full path is one
        of this layout's folders followed by a part of <end>; the file must exist. Returns
        None when no such file is found (the full index after the download will find it)."""
        if "..." not in shown:
            return Path(shown)
        head, _, tail = shown.partition("...")
        for folder in self.layout.media_dirs():
            base = str(folder)
            for i, ch in enumerate(tail):
                if ch not in "\\/":
                    continue
                candidate = base + os.sep + tail[i + 1:]
                if candidate.startswith(head) and candidate.endswith(tail) and len(candidate) > len(shown) \
                        and os.path.isfile(candidate):
                    return Path(candidate)
        return None

    def _record(self, media: MediaRepository, path: Path) -> bool:
        if not _is_inside(path, self.layout.base):
            return False
        kind = self.layout.classify(path)
        if not kind:
            return False
        rel = self.layout.relative(path)
        st = path.stat()
        row = media.get_by_local_path(rel)
        if row is not None and row["download_status"] == "completed":
            return False   # already recorded, or changed since: the full index decides
        ok, _ = looks_valid(path)
        if not ok:
            return False
        digest = sha256_file(path, should_cancel=self.cancel.is_set)
        flush_to_disk(path)
        _, is_new = media.record_local_file(self.account_id, **make_record(rel, *kind, st, digest))
        return is_new
