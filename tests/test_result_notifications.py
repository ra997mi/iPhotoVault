"""Which notifications a finished backup causes, for every result and what came before it."""

import pytest

from app.services.errors import MESSAGES, Outcome
from app.services.sync_engine import SyncMode, SyncResult
from tests.test_worker import make_worker, wctx  # noqa: F401

# before, result -> sent, problems the worker still regards as reported
SENT = """
nothing | success | - | -
nothing | partial | download_failed: Some downloads failed: <partial> | download_failed
nothing | auth_required | auth_expired: iCloud sign-in needed: <auth_required> | auth_expired
nothing | auth_failed | auth_expired: iCloud sign-in needed: <auth_failed> | auth_expired
nothing | not_configured | - | -
nothing | offline | offline: Internet connection lost: <offline> | offline
nothing | icloud_unavailable | - | -
nothing | destination_unavailable | destination_unavailable: Backup drive not available: <destination_unavailable> | destination_unavailable
nothing | disk_full | storage_low: Backup drive almost full: <disk_full> | storage_low
nothing | permission_denied | download_failed: Backup could not run: <permission_denied> | download_failed
nothing | cancelled | - | -
nothing | busy | - | -
nothing | engine_missing | download_failed: Backup could not run: <engine_missing> | download_failed
nothing | stalled | download_failed: Some downloads failed: <stalled> | download_failed
nothing | failed | download_failed: Some downloads failed: <failed> | download_failed
nothing | success, 2 new | new_media: New photos backed up: 2 new photo(s) and video(s) saved. + backup_completed: Backup complete: 3 file(s) downloaded. | -
nothing | success, checked 2 new | - | -
nothing | success with a reservation | backup_completed: Backup finished: 1 file(s) downloaded. But. | -
nothing | partial, 1 new | download_failed: Some downloads failed: <partial> + new_media: New photos backed up: 1 new photo(s) and video(s) saved. + backup_completed: Backup finished: 1 file(s) downloaded. Backup finished, but some files could not be downloaded. They will be tried again automatically. | download_failed
nothing | success, low space | storage_low: Backup drive almost full: Less space is left on the backup drive than your warning level. | storage_low
nothing | cancelled, 1 new | new_media: New photos backed up: 1 new photo(s) and video(s) saved. | -
drive gone | success | resumed: Backup resumed: The backup drive is available again. | -
drive gone | partial | resumed: Backup resumed: The backup drive is available again. + download_failed: Some downloads failed: <partial> | download_failed
drive gone | auth_required | auth_expired: iCloud sign-in needed: <auth_required> | auth_expired destination_unavailable
drive gone | auth_failed | auth_expired: iCloud sign-in needed: <auth_failed> | auth_expired destination_unavailable
drive gone | not_configured | resumed: Backup resumed: The backup drive is available again. | -
drive gone | offline | resumed: Backup resumed: The backup drive is available again. + offline: Internet connection lost: <offline> | offline
drive gone | icloud_unavailable | resumed: Backup resumed: The backup drive is available again. | -
drive gone | destination_unavailable | - | destination_unavailable
drive gone | disk_full | resumed: Backup resumed: The backup drive is available again. + storage_low: Backup drive almost full: <disk_full> | storage_low
drive gone | permission_denied | resumed: Backup resumed: The backup drive is available again. + download_failed: Backup could not run: <permission_denied> | download_failed
drive gone | cancelled | resumed: Backup resumed: The backup drive is available again. | -
drive gone | busy | resumed: Backup resumed: The backup drive is available again. | -
drive gone | engine_missing | resumed: Backup resumed: The backup drive is available again. + download_failed: Backup could not run: <engine_missing> | download_failed
drive gone | stalled | resumed: Backup resumed: The backup drive is available again. + download_failed: Some downloads failed: <stalled> | download_failed
drive gone | failed | resumed: Backup resumed: The backup drive is available again. + download_failed: Some downloads failed: <failed> | download_failed
drive gone | success, 2 new | resumed: Backup resumed: The backup drive is available again. + new_media: New photos backed up: 2 new photo(s) and video(s) saved. + backup_completed: Backup complete: 3 file(s) downloaded. | -
drive gone | success, checked 2 new | resumed: Backup resumed: The backup drive is available again. | -
drive gone | success with a reservation | resumed: Backup resumed: The backup drive is available again. + backup_completed: Backup finished: 1 file(s) downloaded. But. | -
drive gone | partial, 1 new | resumed: Backup resumed: The backup drive is available again. + download_failed: Some downloads failed: <partial> + new_media: New photos backed up: 1 new photo(s) and video(s) saved. + backup_completed: Backup finished: 1 file(s) downloaded. Backup finished, but some files could not be downloaded. They will be tried again automatically. | download_failed
drive gone | success, low space | resumed: Backup resumed: The backup drive is available again. + storage_low: Backup drive almost full: Less space is left on the backup drive than your warning level. | storage_low
drive gone | cancelled, 1 new | resumed: Backup resumed: The backup drive is available again. + new_media: New photos backed up: 1 new photo(s) and video(s) saved. | -
failed | success | - | -
failed | partial | - | download_failed
failed | auth_required | auth_expired: iCloud sign-in needed: <auth_required> | auth_expired download_failed
failed | auth_failed | auth_expired: iCloud sign-in needed: <auth_failed> | auth_expired download_failed
failed | not_configured | - | download_failed
failed | offline | offline: Internet connection lost: <offline> | download_failed offline
failed | icloud_unavailable | - | download_failed
failed | destination_unavailable | destination_unavailable: Backup drive not available: <destination_unavailable> | destination_unavailable download_failed
failed | disk_full | storage_low: Backup drive almost full: <disk_full> | download_failed storage_low
failed | permission_denied | - | download_failed
failed | cancelled | - | download_failed
failed | busy | - | download_failed
failed | engine_missing | - | download_failed
failed | stalled | - | download_failed
failed | failed | - | download_failed
failed | success, 2 new | new_media: New photos backed up: 2 new photo(s) and video(s) saved. + backup_completed: Backup complete: 3 file(s) downloaded. | -
failed | success, checked 2 new | - | -
failed | success with a reservation | backup_completed: Backup finished: 1 file(s) downloaded. But. | -
failed | partial, 1 new | new_media: New photos backed up: 1 new photo(s) and video(s) saved. + backup_completed: Backup finished: 1 file(s) downloaded. Backup finished, but some files could not be downloaded. They will be tried again automatically. | download_failed
failed | success, low space | storage_low: Backup drive almost full: Less space is left on the backup drive than your warning level. | storage_low
failed | cancelled, 1 new | new_media: New photos backed up: 1 new photo(s) and video(s) saved. | download_failed
disk full | success | - | -
disk full | partial | download_failed: Some downloads failed: <partial> | download_failed
disk full | auth_required | auth_expired: iCloud sign-in needed: <auth_required> | auth_expired storage_low
disk full | auth_failed | auth_expired: iCloud sign-in needed: <auth_failed> | auth_expired storage_low
disk full | not_configured | - | -
disk full | offline | offline: Internet connection lost: <offline> | offline storage_low
disk full | icloud_unavailable | - | -
disk full | destination_unavailable | destination_unavailable: Backup drive not available: <destination_unavailable> | destination_unavailable storage_low
disk full | disk_full | - | storage_low
disk full | permission_denied | download_failed: Backup could not run: <permission_denied> | download_failed
disk full | cancelled | - | -
disk full | busy | - | -
disk full | engine_missing | download_failed: Backup could not run: <engine_missing> | download_failed
disk full | stalled | download_failed: Some downloads failed: <stalled> | download_failed
disk full | failed | download_failed: Some downloads failed: <failed> | download_failed
disk full | success, 2 new | new_media: New photos backed up: 2 new photo(s) and video(s) saved. + backup_completed: Backup complete: 3 file(s) downloaded. | -
disk full | success, checked 2 new | - | -
disk full | success with a reservation | backup_completed: Backup finished: 1 file(s) downloaded. But. | -
disk full | partial, 1 new | download_failed: Some downloads failed: <partial> + new_media: New photos backed up: 1 new photo(s) and video(s) saved. + backup_completed: Backup finished: 1 file(s) downloaded. Backup finished, but some files could not be downloaded. They will be tried again automatically. | download_failed
disk full | success, low space | - | storage_low
disk full | cancelled, 1 new | new_media: New photos backed up: 1 new photo(s) and video(s) saved. | -
sign-in | success | - | auth_expired
sign-in | partial | download_failed: Some downloads failed: <partial> | auth_expired download_failed
sign-in | auth_required | - | auth_expired
sign-in | auth_failed | - | auth_expired
sign-in | not_configured | - | auth_expired
sign-in | offline | offline: Internet connection lost: <offline> | auth_expired offline
sign-in | icloud_unavailable | - | auth_expired
sign-in | destination_unavailable | destination_unavailable: Backup drive not available: <destination_unavailable> | auth_expired destination_unavailable
sign-in | disk_full | storage_low: Backup drive almost full: <disk_full> | auth_expired storage_low
sign-in | permission_denied | download_failed: Backup could not run: <permission_denied> | auth_expired download_failed
sign-in | cancelled | - | auth_expired
sign-in | busy | - | auth_expired
sign-in | engine_missing | download_failed: Backup could not run: <engine_missing> | auth_expired download_failed
sign-in | stalled | download_failed: Some downloads failed: <stalled> | auth_expired download_failed
sign-in | failed | download_failed: Some downloads failed: <failed> | auth_expired download_failed
sign-in | success, 2 new | new_media: New photos backed up: 2 new photo(s) and video(s) saved. + backup_completed: Backup complete: 3 file(s) downloaded. | auth_expired
sign-in | success, checked 2 new | - | auth_expired
sign-in | success with a reservation | backup_completed: Backup finished: 1 file(s) downloaded. But. | auth_expired
sign-in | partial, 1 new | download_failed: Some downloads failed: <partial> + new_media: New photos backed up: 1 new photo(s) and video(s) saved. + backup_completed: Backup finished: 1 file(s) downloaded. Backup finished, but some files could not be downloaded. They will be tried again automatically. | auth_expired download_failed
sign-in | success, low space | storage_low: Backup drive almost full: Less space is left on the backup drive than your warning level. | auth_expired storage_low
sign-in | cancelled, 1 new | new_media: New photos backed up: 1 new photo(s) and video(s) saved. | auth_expired
"""

RESULTS = {o.value: dict(outcome=o) for o in Outcome}
RESULTS |= {
    "success, 2 new": dict(outcome=Outcome.SUCCESS, files_downloaded=3, new_media=2),
    "success, checked 2 new": dict(outcome=Outcome.SUCCESS, new_media=2, mode=SyncMode.VERIFY),
    "success with a reservation": dict(outcome=Outcome.SUCCESS, files_downloaded=1, message="But."),
    "partial, 1 new": dict(outcome=Outcome.PARTIAL, files_downloaded=1, new_media=1, files_failed=2),
    "success, low space": dict(outcome=Outcome.SUCCESS, low_space=True),
    "cancelled, 1 new": dict(outcome=Outcome.CANCELLED, files_downloaded=1, new_media=1),
}
BEFORE = {"nothing": [], "drive gone": ["destination_unavailable"], "failed": ["failed"],
          "disk full": ["disk_full"], "sign-in": ["auth_required"]}


def result(name) -> SyncResult:
    values = {"mode": SyncMode.INCREMENTAL, **RESULTS[name]}
    return SyncResult(**{"message": MESSAGES[values["outcome"]], **values})


def short(text: str) -> str:
    """A standard message as <outcome>."""
    return next((f"<{o.value}>" for o, m in MESSAGES.items() if m == text), text)


@pytest.mark.parametrize("before", BEFORE)
def test_notifications_of_a_result(wctx, fake_cloud, before):
    got = []
    for name in RESULTS:
        w = make_worker(wctx, fake_cloud)
        for earlier in BEFORE[before]:
            w._notify_result(1, result(earlier))
        w.notes.sent.clear()
        w._notify_result(1, result(name))
        sent = " + ".join(f"{k.value}: {t}: {short(x)}" for k, t, x in w.notes.sent)
        known = w._notifier_for(1)._active_problems | w.notifier._active_problems
        got.append(" | ".join([before, name, sent or "-", " ".join(sorted(k.value for k in known)) or "-"]))
    assert got == [x for x in SENT.splitlines() if x.startswith(f"{before} | ")]
