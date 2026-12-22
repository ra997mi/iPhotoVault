"""How a backup ends, for every result the download can have: what is returned, how the job is
recorded, which steps ran and whether the database was copied. Pinned before run() was split."""

import errno
import threading

import pytest

from app.icloud.locator import IcloudpdNotFound
from app.services.errors import MESSAGES, Outcome
from app.services.sync_engine import SyncEngine, SyncMode
from app.workers.locks import FileLock
from tests.test_sync_engine import ctx  # noqa: F401

RAISES = {"no engine": IcloudpdNotFound("x"), "not allowed": PermissionError("x"),
          "disk full": OSError(errno.ENOSPC, "x"), "read error": OSError(errno.EIO, "x"),
          "bug": ValueError("x")}

# mode, what happens during the download -> outcome, message, job, history, last event,
# steps shown, albums read, database copied
ENDINGS = """
albums | success | success | standard | completed | succeeded | info | starting>verifying>done | albums+copy
full_scan | auth_failed | auth_failed | standard | failed | not | warning | starting>verifying>done | download
full_scan | auth_required | auth_required | standard | failed | not | warning | starting>verifying>done | download
full_scan | bug | failed | standard | failed | not | warning | starting>done | download
full_scan | busy | busy | standard | failed | not | warning | starting>verifying>done | download
full_scan | cancelled | cancelled | standard | cancelled | not | info | starting>verifying>done | download
full_scan | destination_unavailable | destination_unavailable | standard | failed | not | warning | starting>done | download
full_scan | disk full | disk_full | standard | failed | not | warning | starting>done | download
full_scan | disk_full | disk_full | standard | failed | not | warning | starting>verifying>done | download
full_scan | engine_missing | engine_missing | standard | failed | not | warning | starting>done | download
full_scan | failed | failed | standard | failed | not | warning | starting>verifying>done | download
full_scan | icloud_unavailable | icloud_unavailable | standard | failed | not | warning | starting>verifying>done | download
full_scan | lock taken | busy | standard | failed | not | warning | starting>verifying>done | -
full_scan | no engine | engine_missing | standard | failed | not | warning | starting>done | download
full_scan | not allowed | permission_denied | standard | failed | not | warning | starting>done | download
full_scan | not_configured | not_configured | standard | failed | not | warning | starting>verifying>done | download
full_scan | offline | offline | standard | failed | not | warning | starting>verifying>done | download
full_scan | one file failed | partial | standard | failed | succeeded | warning | starting>verifying>done | download+albums+copy
full_scan | one not in iCloud | success | Backup finished, but 1 item could not be saved, because iCloud has no complete file. See Activity for details. | completed | succeeded | info | starting>verifying>done | download+albums+copy
full_scan | own message | icloud_unavailable | Apple says no. | failed | not | warning | starting>verifying>done | download
full_scan | partial | partial | standard | failed | succeeded | warning | starting>verifying>done | download+albums+copy
full_scan | permission_denied | permission_denied | standard | failed | not | warning | starting>verifying>done | download
full_scan | read error | failed | standard | failed | not | warning | starting>done | download
full_scan | stalled | stalled | standard | failed | not | warning | starting>verifying>done | download
full_scan | stopped | cancelled | standard | cancelled | not | info | starting>done | download+albums
full_scan | success | success | standard | completed | succeeded | info | starting>verifying>done | download+albums+copy
incremental | auth_failed | auth_failed | standard | failed | not | warning | starting>verifying>done | download
incremental | auth_required | auth_required | standard | failed | not | warning | starting>verifying>done | download
incremental | bug | failed | standard | failed | not | warning | starting>done | download
incremental | busy | busy | standard | failed | not | warning | starting>verifying>done | download
incremental | cancelled | cancelled | standard | cancelled | not | info | starting>verifying>done | download
incremental | destination_unavailable | destination_unavailable | standard | failed | not | warning | starting>done | download
incremental | disk full | disk_full | standard | failed | not | warning | starting>done | download
incremental | disk_full | disk_full | standard | failed | not | warning | starting>verifying>done | download
incremental | engine_missing | engine_missing | standard | failed | not | warning | starting>done | download
incremental | failed | failed | standard | failed | not | warning | starting>verifying>done | download
incremental | icloud_unavailable | icloud_unavailable | standard | failed | not | warning | starting>verifying>done | download
incremental | lock taken | busy | standard | failed | not | warning | starting>verifying>done | -
incremental | no engine | engine_missing | standard | failed | not | warning | starting>done | download
incremental | not allowed | permission_denied | standard | failed | not | warning | starting>done | download
incremental | not_configured | not_configured | standard | failed | not | warning | starting>verifying>done | download
incremental | offline | offline | standard | failed | not | warning | starting>verifying>done | download
incremental | one file failed | partial | standard | completed | succeeded | warning | starting>verifying>done | download+copy
incremental | one not in iCloud | success | Backup finished, but 1 item could not be saved, because iCloud has no complete file. See Activity for details. | completed | succeeded | info | starting>verifying>done | download+copy
incremental | own message | icloud_unavailable | Apple says no. | failed | not | warning | starting>verifying>done | download
incremental | partial | partial | standard | completed | succeeded | warning | starting>verifying>done | download+copy
incremental | permission_denied | permission_denied | standard | failed | not | warning | starting>verifying>done | download
incremental | read error | failed | standard | failed | not | warning | starting>done | download
incremental | stalled | stalled | standard | failed | not | warning | starting>verifying>done | download
incremental | stopped | cancelled | standard | cancelled | not | info | starting>done | download
incremental | success | success | standard | completed | succeeded | info | starting>verifying>done | download+copy
rescan | failed | failed | standard | failed | not | warning | starting>verifying>done | download
rescan | partial | partial | standard | failed | succeeded | warning | starting>verifying>done | download+albums+copy
rescan | stopped | cancelled | standard | cancelled | not | info | starting>done | download+albums
rescan | success | success | standard | completed | succeeded | info | starting>verifying>done | download+albums+copy
retry_failed | failed | failed | standard | failed | not | warning | starting>verifying>done | download
retry_failed | partial | partial | standard | failed | succeeded | warning | starting>verifying>done | download+copy
retry_failed | stopped | cancelled | standard | cancelled | not | info | starting>done | download
retry_failed | success | success | standard | completed | succeeded | info | starting>verifying>done | download+copy
verify | success | success | standard | completed | succeeded | info | starting>verifying>done | copy
"""


class Backup(SyncEngine):
    """The real run() around a download that ends as told."""

    def __init__(self, ctx, what):
        self.phases, self.did = [], []
        super().__init__(ctx, on_progress=lambda p: self.phases.append(p.phase))
        self.what, self.cancel, self.lock_wait_s = what, threading.Event(), 0.0

    def _download(self, *args):
        result = args[-1]
        self.did.append("download")
        if self.what in RAISES:
            raise RAISES[self.what]
        if self.what == "stopped":
            self.cancel.set()
        elif self.what == "one file failed":
            result.files_failed = 1
        elif self.what == "one not in iCloud":
            result.files_unavailable = 1
        elif self.what == "own message":
            result.outcome, result.message = Outcome.ICLOUD_UNAVAILABLE, "Apple says no."
        elif self.what in list(Outcome):
            result.outcome = Outcome(self.what)

    def _albums(self, *args):
        self.did.append("albums")

    def _snapshot_database(self, *args):
        self.did.append("copy")


def ending(ctx, mode, what) -> str:
    Backup(ctx, "success").run(SyncMode.FULL)      # the first backup is always a full one
    engine = Backup(ctx, what)
    other = FileLock(engine.session_lock.path)
    if what == "lock taken":
        assert other.acquire(timeout=0)
    try:
        res = engine.run(SyncMode(mode), engine.cancel)
    finally:
        other.release()
    job = ctx.sync.jobs(1)[0]
    history = ctx.db.query_one("SELECT * FROM sync_history ORDER BY id DESC LIMIT 1")
    event = ctx.sync.events(1)[0]
    assert job["id"] == res.job_id == history["job_id"] == event["job_id"] and job["completed_at"]
    assert job["error_message"] == (None if job["status"] == "completed" else res.message)
    assert event["message"].startswith(f"{res.message} (")
    message = "standard" if res.message == MESSAGES[res.outcome] else res.message
    phases = [p for i, p in enumerate(engine.phases) if i == 0 or engine.phases[i - 1] != p]
    return " | ".join([mode, what, res.outcome.value, message, job["status"],
                       "succeeded" if history["succeeded"] else "not", event["level"],
                       ">".join(phases), "+".join(engine.did) or "-"])


WHATS = [o.value for o in Outcome] + list(RAISES) + ["stopped", "one file failed", "one not in iCloud",
                                                      "own message", "lock taken"]
CASES = [(m, w) for m in ("full_scan", "incremental") for w in WHATS] + \
    [(m, w) for m in ("retry_failed", "rescan") for w in ("success", "partial", "failed", "stopped")] + \
    [(m, "success") for m in ("albums", "verify")]


@pytest.mark.parametrize("mode,what", CASES)
def test_ending(ctx, mode, what):
    expected = [x for x in ENDINGS.splitlines() if x.startswith(f"{mode} | {what} | ")]
    assert [ending(ctx, mode, what)] == expected
