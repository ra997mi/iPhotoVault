"""Settings > Maintenance: Clear cache and Reset PhotoVault; grouped sidebar."""

from __future__ import annotations

import pytest

from tests.test_accounts_multi import _auth_factory, _files_in, _record, _service, _with_sara


def test_clear_cache_keeps_records_and_backups(paths, memory_store, tmp_path):
    from app.services.maintenance import clear_cache
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    thumbs = paths.root / "Thumbnails" / "ab"
    thumbs.mkdir(parents=True)
    (thumbs / "ab12.jpg").write_bytes(b"x" * 100)
    (paths.temp_dir / "part.tmp").write_bytes(b"y" * 50)
    (paths.root / "ViewerProbe").mkdir()
    (paths.root / "ViewerProbe" / "probe.json").write_text("{}")
    mine = tmp_path / "Mine" / "Photos"
    mine.mkdir(parents=True)
    (mine / "IMG_1.JPG").write_bytes(b"photo")
    _record(ctx.media, a, "Photos\\IMG_1.JPG", "a" * 64)
    freed = clear_cache(paths)
    assert freed >= 152
    assert not any((paths.root / "Thumbnails").rglob("*.jpg"))
    assert not any(paths.temp_dir.iterdir())
    assert not (paths.root / "ViewerProbe").exists()
    assert (mine / "IMG_1.JPG").exists()
    assert ctx.media.completed_counts_by_type()          # records untouched
    assert ctx.accounts.get(a) and ctx.accounts.get(b)
    ctx.close()


def test_reset_forgets_everything_but_keeps_backup_files(paths, memory_store, tmp_path):
    from app.config import Settings
    from app.services.maintenance import reset_app
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    svc = _service(ctx, memory_store)
    for folder in ("Mine", "Sara"):
        (tmp_path / folder / "Photos").mkdir(parents=True)
        (tmp_path / folder / "Photos" / "IMG_1.HEIC").write_bytes(b"x")
    before = _files_in(tmp_path / "Mine") + _files_in(tmp_path / "Sara")
    _record(ctx.media, a, "Photos\\IMG_1.HEIC", "a" * 64)
    _record(ctx.media, b, "Photos\\IMG_1.HEIC", "b" * 64)
    svc.save_password("me@example.com", "pw1")
    svc.save_password("sara@example.com", "pw2")
    ctx.settings_service.update(theme="dark", sync_interval_minutes=120)
    (paths.root / "Thumbnails").mkdir(exist_ok=True)
    (paths.root / "Thumbnails" / "t.jpg").write_bytes(b"t")

    reset_app(ctx, auth_factory=_auth_factory(memory_store))

    assert ctx.accounts.list() == []
    assert ctx.db.query_one("SELECT COUNT(*) FROM media")[0] == 0
    assert not svc.has_password("me@example.com")
    assert not svc.has_password("sara@example.com")
    s = ctx.settings_service.load()
    assert (s.theme, s.sync_interval_minutes, s.apple_id, s.backup_folder) == \
        (Settings().theme, Settings().sync_interval_minutes, "", "")
    assert not (paths.root / "Thumbnails" / "t.jpg").exists()
    assert _files_in(tmp_path / "Mine") + _files_in(tmp_path / "Sara") == before
    ctx.close()


def test_reset_refused_while_a_backup_runs(paths, memory_store, tmp_path):
    from app.services.maintenance import BackupRunning, reset_app
    from app.workers.locks import FileLock
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    lock = FileLock(ctx.for_account(b).session_dir / ".session.lock")
    assert lock.acquire(0)
    try:
        with pytest.raises(BackupRunning):
            reset_app(ctx, auth_factory=_auth_factory(memory_store))
    finally:
        lock.release()
    assert ctx.accounts.get(a) is not None and ctx.accounts.get(b) is not None   # nothing removed
    ctx.close()


# ---------------------------------------------------------------- GUI
from tests.test_gui import gctx, window  # noqa: E402,F401


def test_sidebar_order_with_settings_at_the_bottom(gctx, qtbot, window):
    win = window()
    side = win.buttons["dashboard"].parentWidget().layout()
    items = [side.itemAt(i) for i in range(side.count())]
    order = [it.widget() for it in items]
    pos = {k: order.index(b) for k, b in win.buttons.items()}
    assert list(pos) == ["dashboard", "icloud", "backup", "activity", "account", "settings"]
    assert sorted(pos.values()) == list(pos.values())
    stretch = next(i for i, it in enumerate(items) if it.spacerItem() and
                   it.spacerItem().expandingDirections())
    assert pos["account"] < stretch < pos["settings"]


def test_reset_needs_the_word(gctx, qtbot, window, monkeypatch):
    win = window()
    page = win.pages["settings"]
    monkeypatch.setattr(page, "_ask_reset_word", lambda: "reset please")
    page._reset()
    assert gctx.accounts.configured()                     # wrong word: nothing happens
    monkeypatch.setattr(page, "_ask_reset_word", lambda: "RESET")
    page._reset()
    assert gctx.accounts.list() == []
    assert win.current_page() is win.pages["account"]


def test_clear_cache_button(gctx, qtbot, window):
    win = window()
    thumbs = gctx.paths.root / "Thumbnails" / "zz"
    thumbs.mkdir(parents=True, exist_ok=True)
    (thumbs / "x.jpg").write_bytes(b"x")
    win.pages["settings"]._clear_cache()
    assert not (thumbs / "x.jpg").exists()
    assert gctx.accounts.configured()
