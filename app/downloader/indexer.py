"""Library indexer: verifies files on disk and records them in the database.

After every icloudpd run the indexer walks the backup folder:
- new or changed files are format-checked and SHA-256 hashed, then recorded as
  completed (only now do they count as backed up);
- unchanged files (same size and modification time) are skipped unless a full
  verification is requested;
- a file whose content no longer matches its recorded hash, or that fails the
  format check, is moved to Quarantine\\ (never deleted) so icloudpd downloads a
  fresh copy on the next full scan;
- recorded files that have disappeared are marked missing - but only when the
  backup drive itself is present, so unplugging a drive never looks like data loss.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from app.database.repositories import MediaRepository
from app.storage.atomic import atomic_move
from app.storage.hashing import sha256_file
from app.storage.layout import LibraryLayout
from app.storage.verify import looks_valid

log = logging.getLogger(__name__)

# Verified files are committed in batches: one durable commit per batch instead of per file
# (with synchronous=FULL each commit waits for the disk). A crash loses at most one batch of
# records; those files are still on disk and are simply hashed again on the next run.
BATCH_FILES = 200
BATCH_SECONDS = 2.0


@dataclass
class IndexResult:
    scanned: int = 0
    new_files: int = 0
    new_bytes: int = 0
    unchanged: int = 0
    rehashed: int = 0
    quarantined: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    duplicates_found: int = 0
    cancelled: bool = False


def _capture_date(mtime: float) -> str:
    # icloudpd sets each file's modification time to the photo's creation date.
    return datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")


def make_record(rel: str, media_type: str, version: str, st: os.stat_result, digest: str) -> dict:
    """The fields `MediaRepository.record_local_file` needs for one verified file."""
    return dict(local_path=rel, media_type=media_type, asset_version=version,
                file_size=st.st_size, mtime_ns=st.st_mtime_ns, sha256=digest,
                capture_date=_capture_date(st.st_mtime))


class LibraryIndexer:
    def __init__(self, media: MediaRepository, layout: LibraryLayout, account_id: int) -> None:
        self.media = media
        self.layout = layout
        self.account_id = account_id

    def iter_media_files(self):
        for base in self.layout.media_dirs():
            if not base.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for name in filenames:
                    path = Path(dirpath) / name
                    kind = self.layout.classify(path)
                    if kind:
                        yield path, kind

    def run(self, *, full_verify: bool = False, cancel: threading.Event | None = None,
            progress: Callable[[str, int], None] | None = None) -> IndexResult:
        res = IndexResult()
        self.layout.forget_resolved_root()   # the folder may point somewhere else since last run
        known = {r["local_path"].lower(): r for r in self.media.completed_for_account(self.account_id)}
        seen: set[str] = set()
        # Verified files waiting to be written. Only the write itself holds the database lock,
        # never the hashing of a (possibly huge) file.
        pending: list[dict] = []
        pending_since = 0.0
        pending_digests: set[str] = set()

        def flush() -> None:
            nonlocal pending_since
            if not pending:
                return
            def record(recs: list[dict]) -> None:
                with self.media.db.transaction():
                    added = [rec for rec in recs
                             if self.media.record_local_file(self.account_id, **rec)[1]]
                res.new_files += len(added)
                res.new_bytes += sum(rec["file_size"] for rec in added)

            batch = list(pending)
            pending.clear()
            pending_digests.clear()
            try:
                record(batch)
            except Exception:
                # One file that cannot be recorded must not hold back the rest of its batch:
                # record them one at a time, so the files before it are kept and only it fails.
                for rec in batch:
                    record([rec])

        for path, (media_type, version) in self.iter_media_files():
            if cancel and cancel.is_set():
                res.cancelled = True
                flush()
                return res
            res.scanned += 1
            rel = self.layout.relative(path)
            seen.add(rel.lower())
            try:
                st = path.stat()
            except OSError:
                continue
            row = known.get(rel.lower())
            if row and not full_verify and row["file_size"] == st.st_size and row["mtime_ns"] == st.st_mtime_ns:
                res.unchanged += 1
                continue
            if progress:
                progress(rel, res.scanned)
            ok, reason = looks_valid(path)
            if not ok:
                flush()
                self._quarantine(path, rel, row["id"] if row else None, reason, res)
                continue
            try:
                digest = sha256_file(path, should_cancel=(cancel.is_set if cancel else None))
            except InterruptedError:
                res.cancelled = True
                flush()
                return res
            except OSError as exc:
                log.warning("Cannot read %s: %s", rel, exc.strerror)
                continue
            if row and row["sha256"] != digest:
                flush()
                self._quarantine(path, rel, row["id"], "content changed since it was verified", res)
                continue
            if row:
                res.rehashed += 1
            if not row and (digest in pending_digests or self.media.find_by_sha256(digest)):
                res.duplicates_found += 1  # same content already stored under another name
            if not pending:
                pending_since = time.monotonic()
            pending.append(make_record(rel, media_type, version, st, digest))
            pending_digests.add(digest)
            if len(pending) >= BATCH_FILES or time.monotonic() - pending_since >= BATCH_SECONDS:
                flush()
        flush()

        if self.layout.root.exists():  # drive present: absent files are really missing
            with self.media.db.transaction():
                for key, row in known.items():
                    if key not in seen:
                        self.media.mark_missing(row["id"], "File is no longer in the backup folder")
                        res.missing.append(row["local_path"])
        return res

    def _quarantine(self, path: Path, rel: str, media_id: int | None, reason: str,
                    res: IndexResult) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        parts = rel.split("\\")
        dest = self.layout.quarantine_dir.joinpath(*parts[:-1], f"{parts[-1]}.{stamp}")
        try:
            atomic_move(path, dest)
        except OSError as exc:
            log.error("Could not move damaged file %s aside: %s", rel, exc)
            return
        log.warning("Moved damaged file %s to Quarantine (%s)", rel, reason)
        res.quarantined.append(rel)
        if media_id:
            self.media.set_quarantined(media_id, self.layout.relative(dest), reason)
