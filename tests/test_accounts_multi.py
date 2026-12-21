from dataclasses import replace

import pytest

from app.config import ACCOUNT_FIELDS, effective_settings
from app.database.connection import Database
from app.database.migrations import MIGRATIONS, apply_migrations
from app.services.app_context import bootstrap


def _boot(paths, memory_store):
    return bootstrap(paths, credentials=memory_store, console_logging=False)


def test_upgrade_adopts_current_account(paths, memory_store, tmp_path):
    ctx = _boot(paths, memory_store)
    folder = str(tmp_path / "Backup")
    ctx.settings_service.update(apple_id="me@example.com", backup_folder=folder,
                                include_hidden_in_backups=False)
    ctx.close()
    ctx = _boot(paths, memory_store)
    rows = ctx.accounts.configured()
    assert len(rows) == 1
    assert rows[0]["backup_folder"] == folder
    assert rows[0]["include_hidden"] == 0
    assert rows[0]["session_dir"] is None
    ctx.close()


def test_adopt_is_idempotent(paths, memory_store, tmp_path):
    ctx = _boot(paths, memory_store)
    ctx.settings_service.update(apple_id="me@example.com", backup_folder=str(tmp_path / "B"))
    ctx.close()
    ctx = _boot(paths, memory_store)
    aid = ctx.accounts.configured()[0]["id"]
    ctx.accounts.update_profile(aid, display_name="Me")
    ctx.close()
    ctx = _boot(paths, memory_store)
    rows = ctx.accounts.configured()
    assert len(rows) == 1 and rows[0]["display_name"] == "Me"
    ctx.close()


def test_effective_settings_swaps_account_fields(paths, memory_store, tmp_path):
    ctx = _boot(paths, memory_store)
    aid = ctx.accounts.upsert("sara@example.com")
    ctx.accounts.update_profile(aid, backup_folder=str(tmp_path / "X"), icloud_domain="cn",
                                include_hidden=0)
    base = ctx.settings_service.load()
    eff = effective_settings(base, ctx.accounts.get(aid))
    assert eff.backup_folder == str(tmp_path / "X")
    assert eff.icloud_domain == "cn"
    assert eff.apple_id == "sara@example.com"
    assert eff.include_hidden_in_backups is False
    assert isinstance(eff.store_apple_id_password, bool)
    assert eff.sync_interval_minutes == base.sync_interval_minutes
    assert set(ACCOUNT_FIELDS) >= {"apple_id", "backup_folder"}
    ctx.close()


def test_update_profile_rejects_unknown_column(paths, memory_store):
    ctx = _boot(paths, memory_store)
    aid = ctx.accounts.upsert("a@example.com")
    for bad in ("bogus", "account_identifier", "id", "auth_status"):
        with pytest.raises(ValueError):
            ctx.accounts.update_profile(aid, **{bad: "x"})
    ctx.close()


def test_existing_records_survive_migration(tmp_path):
    db = Database(tmp_path / "v1.db")
    apply_migrations(db, MIGRATIONS[:1])
    with db.transaction() as c:
        c.execute("INSERT INTO accounts(account_identifier, created_at) VALUES ('a@x.com','t')")
        c.execute("INSERT INTO media(account_id, icloud_asset_id, filename, media_type, "
                  "sha256, local_path, file_size, download_status, first_seen_at, last_seen_at, "
                  "verified_at) VALUES (1,'A1','IMG_1.HEIC','photo',?, 'Photos/IMG_1.HEIC', 5, "
                  "'completed','t','t','t')", ("0" * 64,))
    apply_migrations(db)
    row = db.query_one("SELECT download_status, local_path FROM media")
    assert row["download_status"] == "completed" and row["local_path"] == "Photos/IMG_1.HEIC"
    acc = db.query_one("SELECT * FROM accounts")
    assert acc["icloud_domain"] == "com" and acc["enabled"] == 1 and acc["backup_folder"] is None
    db.close()


def test_effective_backup_folder_never_falls_back_to_global(paths, memory_store, tmp_path):
    ctx = _boot(paths, memory_store)
    ctx.settings_service.update(backup_folder=str(tmp_path / "First"))
    aid = ctx.accounts.upsert("new@example.com")
    eff = effective_settings(ctx.settings_service.load(), ctx.accounts.get(aid))
    assert eff.backup_folder == ""
    ctx.close()


# ---------------------------------------------------------------- repositories by account
def _two_accounts(db):
    from app.database.repositories import AccountRepository
    accounts = AccountRepository(db)
    return accounts, accounts.upsert("a@example.com"), accounts.upsert("b@example.com")


def _record(media, account, path, sha, **kw):
    return media.record_local_file(account, local_path=path, media_type="photo",
                                   asset_version="original", file_size=10, mtime_ns=1,
                                   sha256=sha, capture_date=kw.get("capture_date", "2025-03-01"))


def test_same_relative_path_in_two_accounts(db):
    from app.database.repositories import MediaRepository
    _, a, b = _two_accounts(db)
    media = MediaRepository(db)
    path = "Photos\\2025\\2025-03\\IMG_0001.HEIC"
    ida, _ = _record(media, a, path, "a" * 64)
    idb, _ = _record(media, b, path, "b" * 64)
    assert ida != idb
    assert media.counts_by_status() == {"completed": 2}
    assert MediaRepository(db, a).get_by_local_path(path)["id"] == ida
    assert MediaRepository(db, b).get_by_local_path(path)["id"] == idb


def test_scoped_search_and_stats(db):
    from app.database.repositories import MediaRepository
    _, a, b = _two_accounts(db)
    media = MediaRepository(db)
    _record(media, a, "Photos\\1.HEIC", "1" * 64)
    _record(media, a, "Photos\\2.HEIC", "2" * 64)
    _record(media, b, "Photos\\3.HEIC", "3" * 64)
    assert len(MediaRepository(db, a).search()) == 2
    assert MediaRepository(db, b).change_marker()[0] == 1
    assert MediaRepository(db, a).counts_by_status() == {"completed": 2}
    assert MediaRepository(db, b).total_bytes_stored() == 10
    assert media.counts_by_status() == {"completed": 3}
    assert len(media.search()) == 3


def test_scoped_duplicates_and_jobs(db):
    from app.database.repositories import MediaRepository, SyncRepository
    _, a, b = _two_accounts(db)
    media = MediaRepository(db)
    _record(media, a, "Photos\\1.HEIC", "c" * 64)
    _record(media, b, "Photos\\1.HEIC", "c" * 64)
    assert MediaRepository(db, a).duplicate_groups() == []
    assert len(media.duplicate_groups()) == 1
    assert len(MediaRepository(db, a).find_by_sha256("c" * 64)) == 1
    sync = SyncRepository(db)
    job = sync.create_job("full_scan", b)
    sync.set_status(job, "completed")
    sync.add_event(job, "info", "hello")
    sync.record_history(job_id=job, started_at="t", completed_at="t", files_found=1,
                        files_downloaded=1, files_failed=0, bytes_downloaded=1, succeeded=True)
    assert not SyncRepository(db, a).has_completed(["full_scan"])
    assert SyncRepository(db, b).has_completed(["full_scan"])
    assert SyncRepository(db, a).jobs() == []
    assert SyncRepository(db, a).events() == []
    assert SyncRepository(db, a).last_successful() is None
    assert len(SyncRepository(db, b).events()) == 1
    assert SyncRepository(db, b).last_successful() is not None


def test_delete_account_data(db):
    from app.database.repositories import MediaRepository, SyncRepository
    accounts, a, b = _two_accounts(db)
    media = MediaRepository(db)
    sync = SyncRepository(db)
    for acc, name in ((a, "A"), (b, "B")):
        mid, _ = _record(media, acc, f"Photos\\{name}.HEIC", name.lower() * 64)
        media.replace_album_members(acc, "Trip", [mid])
        job = sync.create_job("incremental", acc)
        sync.add_event(job, "info", name)
        sync.record_history(job_id=job, started_at="t", completed_at="t", files_found=1,
                            files_downloaded=1, files_failed=0, bytes_downloaded=1,
                            succeeded=True)
    accounts.delete_account_data(a)
    assert accounts.get(a) is None
    assert MediaRepository(db, a).counts_by_status() == {}
    assert MediaRepository(db, a).albums_with_counts(a) == []
    assert SyncRepository(db, a).jobs() == []
    assert db.query_one("SELECT COUNT(*) FROM sync_events")[0] == 1
    assert db.query_one("SELECT COUNT(*) FROM sync_history")[0] == 1
    assert MediaRepository(db, b).counts_by_status() == {"completed": 1}
    assert [r["name"] for r in MediaRepository(db, b).albums_with_counts()] == ["Trip"]
    assert accounts.get(b) is not None

# ---------------------------------------------------------------- account-scoped context
def _with_sara(paths, memory_store, tmp_path):
    from app.services.app_context import adopt_current_account
    ctx = _boot(paths, memory_store)
    ctx.settings_service.update(apple_id="me@example.com", backup_folder=str(tmp_path / "Mine"))
    a = adopt_current_account(ctx)
    b = ctx.accounts.upsert("sara@example.com")
    ctx.accounts.update_profile(b, display_name="Sara", backup_folder=str(tmp_path / "Sara"),
                                session_dir=str(paths.session_dir / "accounts" / str(b)))
    return ctx, a, b


def test_scoped_settings_update_routes_fields(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    scoped = ctx.for_account(b).settings_service
    new = tmp_path / "SaraNew"
    result = scoped.update(backup_folder=str(new), sync_interval_minutes=45,
                           include_hidden_in_backups=False)
    assert result.backup_folder == str(new) and result.apple_id == "sara@example.com"
    assert ctx.accounts.get(b)["backup_folder"] == str(new)
    assert ctx.accounts.get(b)["include_hidden"] == 0
    assert ctx.settings_service.load().sync_interval_minutes == 45
    assert ctx.settings_service.load().backup_folder == str(tmp_path / "Mine")
    assert ctx.settings_service.load().include_hidden_in_backups is True
    assert ctx.accounts.get(a)["backup_folder"] == str(tmp_path / "Mine")
    assert ctx.for_account(a).settings.sync_interval_minutes == 45
    assert ctx.for_account(a).settings.backup_folder == str(tmp_path / "Mine")
    with pytest.raises(ValueError, match="cannot be changed"):
        scoped.update(apple_id="other@example.com")
    with pytest.raises(ValueError):
        scoped.update(backup_folder="relative\\path")
    assert ctx.accounts.get(b)["backup_folder"] == str(new)
    # save() with the effective settings changes only what differs
    scoped.save(replace(scoped.load(), icloud_domain="cn"))
    assert ctx.accounts.get(b)["icloud_domain"] == "cn"
    assert ctx.settings_service.load().icloud_domain == "com"
    ctx.close()


def test_scoped_context_and_clone_keep_the_account(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    assert ctx.account_id is None and ctx.session_dir == paths.session_dir
    scoped = ctx.for_account(b)
    assert scoped.account_id == b and scoped.db is ctx.db
    assert scoped.media.account_id == b and scoped.sync.account_id == b
    clone = scoped.clone_for_thread()
    try:
        assert clone.account_id == b and clone.session_dir == scoped.session_dir
        assert clone.db is not ctx.db and clone.settings.apple_id == "sara@example.com"
    finally:
        clone.close()
    with pytest.raises(ValueError):
        ctx.for_account(9999)
    ctx.close()


def test_sign_in_other_account_during_backup(paths, memory_store, tmp_path, fake_cloud):
    import time
    from app.icloud.auth import AuthService, AuthState
    from app.workers.locks import FileLock
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    ctx_a, ctx_b = ctx.for_account(a), ctx.for_account(b)
    fake_cloud.set(auth="2fa")
    lock = FileLock(ctx_a.session_dir / ".session.lock")
    assert lock.acquire(timeout=1)   # A's backup holds its session
    auth = AuthService(session_dir=ctx_b.session_dir, settings_provider=lambda: ctx_b.settings,
                       password_store=memory_store, engine=fake_cloud.engine)
    try:
        auth.sign_in("sara@example.com", "pw")
        deadline = time.monotonic() + 10
        while auth.status.state not in (AuthState.NEEDS_CODE, AuthState.SIGNED_IN) \
                and time.monotonic() < deadline:
            time.sleep(0.05)
        assert auth.status.state in (AuthState.NEEDS_CODE, AuthState.SIGNED_IN), auth.status
        call = fake_cloud.calls()[-1]
        assert call[call.index("--cookie-directory") + 1] == str(ctx_b.session_dir)
    finally:
        auth.cancel()
        auth.wait(10)
        lock.release()
        ctx.close()


def test_sign_out_only_own_files(tmp_path, memory_store):
    from app.icloud.auth import AuthService
    from app.config import Settings
    session = tmp_path / "Session"
    (session / "accounts" / "2").mkdir(parents=True)
    names = ["meexamplecom", "meexamplecom.session", "saraexamplecom",
             "saraexamplecom.session", ".session.lock"]
    for name in names:
        (session / name).write_text("x")
    (session / "accounts" / "2" / "saraexamplecom").write_text("x")
    memory_store.set_secret("me@example.com", "pw")
    auth = AuthService(session_dir=session, settings_provider=Settings, password_store=memory_store)
    auth.sign_out("Me@Example.com", only_own_files=True)
    left = sorted(p.name for p in session.iterdir())
    assert left == sorted([".session.lock", "accounts", "saraexamplecom",
                           "saraexamplecom.session"])
    assert (session / "accounts" / "2" / "saraexamplecom").exists()
    assert memory_store.get_secret("me@example.com") is None
    # a full sign-out of the legacy folder keeps the other accounts' session folders
    auth.sign_out("sara@example.com")
    assert sorted(p.name for p in session.iterdir()) == [".session.lock", "accounts"]
    assert (session / "accounts" / "2" / "saraexamplecom").exists()


# ---------------------------------------------------------------- add and remove accounts
def _service(ctx, memory_store):
    from app.services.account_service import AccountService
    return AccountService(ctx.accounts, memory_store, ctx=ctx)


def _auth_factory(memory_store):
    from app.icloud.auth import AuthService

    def factory(scoped):
        return AuthService(session_dir=scoped.session_dir, settings_provider=lambda: scoped.settings,
                           password_store=memory_store)
    return factory


def test_add_account_folder_rules(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    mine = tmp_path / "Mine"
    assert svc.check_new_folder(str(mine))
    assert svc.check_new_folder(str(mine / "Sub"))        # nested inside
    assert svc.check_new_folder(str(tmp_path))            # contains
    assert svc.check_new_folder("relative\\folder")       # not absolute
    assert svc.check_new_folder(str(tmp_path / "Dad")) is None   # sibling
    # excluding the account itself lets its own folder pass
    assert svc.check_new_folder(str(mine), exclude_account=a) is None
    ctx.close()


def test_add_account_creates_own_session_folder(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    new_id = svc.add_account(" Dad@Example.com ", "Dad", str(tmp_path / "Dad"))
    row = ctx.accounts.get(new_id)
    expected = paths.session_dir / "accounts" / str(new_id)
    assert row["account_identifier"] == "dad@example.com"
    assert row["display_name"] == "Dad" and row["backup_folder"] == str(tmp_path / "Dad")
    assert row["session_dir"] == str(expected) and expected.is_dir()
    assert row["position"] == max(ctx.accounts.get(a)["position"], ctx.accounts.get(b)["position"]) + 1
    with pytest.raises(ValueError, match="already added"):
        svc.add_account("dad@example.com", "Dad2", str(tmp_path / "Dad2"))
    ctx.close()


def _files_in(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


def test_remove_account_keeps_files(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    sara_dir = tmp_path / "Sara"
    (sara_dir / "Photos").mkdir(parents=True)
    (sara_dir / "Photos" / "IMG_1.HEIC").write_bytes(b"x")
    before = _files_in(sara_dir)
    _record(ctx.media, b, "Photos\\IMG_1.HEIC", "c" * 64)
    svc.save_password("sara@example.com", "pw")
    session = ctx.for_account(b).session_dir
    (session / "saraexamplecom").write_text("cookie")
    ctx.settings_service.update(selected_account_id=b)
    svc.remove_account(b, auth_factory=_auth_factory(memory_store))
    assert _files_in(sara_dir) == before
    assert ctx.accounts.get(b) is None
    assert ctx.db.query_one("SELECT COUNT(*) FROM media WHERE account_id=?", (b,))[0] == 0
    assert not svc.has_password("sara@example.com")
    assert not session.exists()
    assert ctx.settings_service.load().selected_account_id == 0
    assert ctx.accounts.get(a) is not None
    ctx.close()


def test_remove_legacy_account_keeps_other_sessions(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    legacy = paths.session_dir
    sara_session = ctx.for_account(b).session_dir     # accounts\\<id>, inside the legacy folder
    (sara_session / "saraexamplecom").write_text("x")
    for name in ("meexamplecom", "meexamplecom.session", "otherexamplecom",
                 "otherexamplecom.session"):
        (legacy / name).write_text("x")
    svc.remove_account(a, auth_factory=_auth_factory(memory_store))
    left = sorted(p.name for p in legacy.iterdir() if p.name != ".session.lock")
    assert left == ["accounts", "otherexamplecom", "otherexamplecom.session"]
    assert (sara_session / "saraexamplecom").exists()
    assert ctx.accounts.get(a) is None
    assert ctx.accounts.get(b) is not None
    ctx.close()


def test_removed_legacy_account_is_not_adopted_again(paths, memory_store, tmp_path):
    from app.services.app_context import adopt_current_account
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    svc.remove_account(a, auth_factory=_auth_factory(memory_store))
    settings = ctx.settings_service.load()
    assert settings.apple_id == "" and settings.backup_folder == ""
    assert adopt_current_account(ctx) is None
    ctx.close()
    ctx = _boot(paths, memory_store)
    assert [r["account_identifier"] for r in ctx.accounts.list()] == ["sara@example.com"]
    ctx.close()


def test_removing_an_account_typed_with_capitals_forgets_it(paths, memory_store, tmp_path):
    from app.services.app_context import adopt_current_account
    ctx = _boot(paths, memory_store)
    ctx.settings_service.update(apple_id="Me@Example.com", backup_folder=str(tmp_path / "B"))
    a = adopt_current_account(ctx)
    ctx.db.execute("UPDATE accounts SET account_identifier='Me@Example.com' WHERE id=?", (a,))
    _service(ctx, memory_store).remove_account(a, auth_factory=_auth_factory(memory_store))
    assert ctx.settings_service.load().apple_id == ""
    ctx.close()


def test_remove_refused_while_backup_runs(paths, memory_store, tmp_path):
    from app.workers.locks import FileLock
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    lock = FileLock(ctx.for_account(b).session_dir / ".session.lock")
    assert lock.acquire()
    try:
        with pytest.raises(RuntimeError, match="backup running"):
            svc.remove_account(b, auth_factory=_auth_factory(memory_store))
    finally:
        lock.release()
    assert ctx.accounts.get(b) is not None
    ctx.close()


def test_new_folder_rejects_app_data_and_session_folders(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    assert svc.check_new_folder(str(paths.session_dir / "accounts" / str(b) / "Photos"))
    assert svc.check_new_folder(str(paths.session_dir))
    assert svc.check_new_folder(str(paths.root))
    assert svc.check_new_folder(str(paths.root.parent))     # contains the app data folder
    ctx.close()


def test_remove_keeps_backup_files_inside_session_folder(paths, memory_store, tmp_path):
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    session = ctx.for_account(b).session_dir
    folder = session / "Photos"
    folder.mkdir()
    (folder / "IMG_1.HEIC").write_bytes(b"x")
    ctx.accounts.update_profile(b, backup_folder=str(folder))   # bypasses check_new_folder
    svc.remove_account(b, auth_factory=_auth_factory(memory_store))
    assert (folder / "IMG_1.HEIC").read_bytes() == b"x"
    assert ctx.accounts.get(b) is None
    ctx.close()


def _adopt_after_apple_id_change(paths, memory_store, tmp_path, sara_folder):
    """Dad's account is set up; then the global Apple ID changes to Sara's while the global
    backup folder is `sara_folder` (e.g. --set-apple-id or --import-settings)."""
    ctx = _boot(paths, memory_store)
    dad_folder = str(tmp_path / "DadBackup")
    ctx.settings_service.update(apple_id="dad@example.com", backup_folder=dad_folder)
    ctx.close()
    ctx = _boot(paths, memory_store)                    # adopts Dad (legacy session folder)
    ctx.settings_service.update(apple_id="sara@example.com", backup_folder=sara_folder)
    ctx.close()
    return _boot(paths, memory_store)                   # adopts Sara


@pytest.mark.parametrize("sub", ["", "Sara"])
def test_adopt_never_shares_a_folder_or_session(paths, memory_store, tmp_path, sub):
    folder = tmp_path / "DadBackup" / sub if sub else tmp_path / "DadBackup"
    ctx = _adopt_after_apple_id_change(paths, memory_store, tmp_path, str(folder))
    try:
        dad = ctx.accounts.get_by_identifier("dad@example.com")
        sara = ctx.accounts.get_by_identifier("sara@example.com")
        assert dad["backup_folder"] == str(tmp_path / "DadBackup")
        assert dad["session_dir"] is None
        assert sara["backup_folder"] is None                 # not Dad's folder
        assert sara["session_dir"] == str(paths.session_dir / "accounts" / str(sara["id"]))
        assert [r["id"] for r in ctx.accounts.configured()] == [dad["id"]]
        assert not (folder / "Sara").exists() if sub else True   # nothing created
    finally:
        ctx.close()


def test_adopt_second_account_with_own_folder_gets_own_session(paths, memory_store, tmp_path):
    ctx = _adopt_after_apple_id_change(paths, memory_store, tmp_path, str(tmp_path / "SaraBackup"))
    try:
        sara = ctx.accounts.get_by_identifier("sara@example.com")
        assert sara["backup_folder"] == str(tmp_path / "SaraBackup")
        assert sara["session_dir"] == str(paths.session_dir / "accounts" / str(sara["id"]))
    finally:
        ctx.close()


def test_new_accounts_start_without_automatic_backups(paths, memory_store, tmp_path):
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    svc = _service(ctx, memory_store)
    new_id = svc.add_account("mum@example.com", "Mum", str(tmp_path / "Mum"))
    assert ctx.accounts.get(new_id)["enabled"] == 0      # the user turns them on
    ctx.close()
