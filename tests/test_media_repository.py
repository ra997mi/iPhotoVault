import hashlib

import pytest

from app.database.repositories import (AccountRepository, DiscoveredAsset, IntegrityMismatch)

SHA_A = hashlib.sha256(b"a").hexdigest()
SHA_B = hashlib.sha256(b"b").hexdigest()


def asset(i="AAA", size=100, version="original", mtype="photo"):
    return DiscoveredAsset(icloud_asset_id=i, filename=f"IMG_{i}.HEIC", media_type=mtype,
                           original_size=size, capture_date="2025-06-01T10:00:00+00:00",
                           asset_version=version)


def complete(media, mid, path="Photos/2025/IMG.HEIC", size=100, sha=SHA_A):
    media.mark_completed(mid, local_path=path, file_size=size, sha256=sha)


def test_upsert_is_idempotent(media, account_id):
    a = media.upsert_discovered(account_id, asset())
    b = media.upsert_discovered(account_id, asset())
    assert a == b
    assert media.counts_by_status() == {"pending": 1}


def test_versions_are_separate_records(media, account_id):
    a = media.upsert_discovered(account_id, asset())
    b = media.upsert_discovered(account_id, asset(version="live_video", mtype="live_photo_video"))
    assert a != b


def test_same_asset_id_under_two_accounts(db, media, account_id):
    other = AccountRepository(db).upsert("second@example.com")
    assert media.upsert_discovered(account_id, asset()) != media.upsert_discovered(other, asset())


def test_rediscovery_does_not_reset_completed(media, account_id):
    mid = media.upsert_discovered(account_id, asset())
    complete(media, mid)
    media.upsert_discovered(account_id, asset())
    assert media.get(mid)["download_status"] == "completed"


def test_crash_recovery_requeues_inflight(media, account_id):
    ids = [media.upsert_discovered(account_id, asset(str(i))) for i in range(3)]
    media.db.execute("UPDATE media SET download_status='downloading' WHERE id=?", (ids[0],))
    media.db.execute("UPDATE media SET download_status='verifying' WHERE id=?", (ids[1],))
    assert media.reset_interrupted() == 2
    assert media.counts_by_status() == {"pending": 3}


def test_completion_requires_valid_hash(media, account_id):
    mid = media.upsert_discovered(account_id, asset())
    with pytest.raises(ValueError):
        media.mark_completed(mid, local_path="x", file_size=100, sha256="not-a-hash")


def test_size_mismatch_is_rejected(media, account_id):
    mid = media.upsert_discovered(account_id, asset(size=100))
    with pytest.raises(IntegrityMismatch):
        media.mark_completed(mid, local_path="x", file_size=99, sha256=SHA_A)
    assert media.get(mid)["download_status"] != "completed"


def test_verified_original_never_replaced_by_different_content(media, account_id):
    mid = media.upsert_discovered(account_id, asset())
    complete(media, mid)
    with pytest.raises(IntegrityMismatch):
        media.mark_completed(mid, local_path="other", file_size=100, sha256=SHA_B)
    assert media.get(mid)["sha256"] == SHA_A


def test_local_path_collision_is_prevented(media, account_id):
    a = media.upsert_discovered(account_id, asset("A"))
    b = media.upsert_discovered(account_id, asset("B"))
    complete(media, a, path="Photos/IMG.HEIC")
    with pytest.raises(Exception):
        media.mark_completed(b, local_path="photos/img.heic", file_size=100, sha256=SHA_B)


def test_reset_failed_puts_items_back_in_the_queue(media, account_id):
    mid = media.upsert_discovered(account_id, asset())
    media.db.execute("UPDATE media SET download_status='failed' WHERE id=?", (mid,))
    assert media.reset_failed() == 1
    assert media.get(mid)["download_status"] == "pending"


def test_missing_file_requeue(media, account_id):
    mid = media.upsert_discovered(account_id, asset())
    complete(media, mid)
    media.mark_missing(mid)
    assert media.get(mid)["download_status"] == "missing"
    assert media.requeue_missing() == 1
    assert media.get(mid)["download_status"] == "pending"


def test_duplicate_report(media, account_id):
    a = media.upsert_discovered(account_id, asset("A"))
    b = media.upsert_discovered(account_id, asset("B"))
    complete(media, a, path="one.heic")
    complete(media, b, path="two.heic")
    groups = media.duplicate_groups()
    assert len(groups) == 1 and sorted(groups[0]["media_ids"]) == sorted([a, b])
    assert len(media.find_by_sha256(SHA_A)) == 2


def test_albums_many_to_many(media, account_id):
    mid = media.upsert_discovered(account_id, asset())
    media.replace_album_members(account_id, "Holiday", [mid])
    media.replace_album_members(account_id, "Favourites", [mid])
    media.replace_album_members(account_id, "Holiday", [mid])
    assert media.albums_for(mid) == ["Favourites", "Holiday"]


def test_sync_jobs_and_history(sync):
    job = sync.create_job("full_scan")
    sync.set_status(job, "running")
    assert sync.abandon_running() == 1
    sync.record_history(job_id=job, started_at="2026-01-01T00:00:00+00:00",
                        completed_at="2026-01-01T01:00:00+00:00", files_found=10,
                        files_downloaded=9, files_failed=1, bytes_downloaded=1234, succeeded=True)
    assert sync.last_successful()["files_downloaded"] == 9
    with pytest.raises(ValueError):
        sync.create_job("delete_everything")


def test_search_hidden_items(media, account_id):
    a = media.upsert_discovered(account_id, asset("AAA"))
    complete(media, a, path="Photos\\2025\\IMG_AAA.HEIC", sha=SHA_A)
    b = media.upsert_discovered(account_id, asset("BBB"))
    complete(media, b, path="Hidden\\Photos\\2025\\IMG_BBB.HEIC", sha=SHA_B)
    assert [r["id"] for r in media.search(hidden=True)] == [b]
    assert [r["id"] for r in media.search(hidden=False)] == [a]
    assert len(media.search()) == 2            # the Photos/Videos pages still show everything
    assert media.count_hidden() == 1


def test_change_marker_moves_on_new_completed_file(db, media, account_id):
    before = media.change_marker()
    media.record_local_file(account_id, local_path="Photos\\2025\\IMG_1.JPG", media_type="photo",
                            asset_version="original", file_size=10, mtime_ns=1, sha256=SHA_A,
                            capture_date=None)
    after = media.change_marker()
    assert after != before
    AccountRepository(db).upsert("other@example.com")       # unrelated write
    assert media.change_marker() == after
