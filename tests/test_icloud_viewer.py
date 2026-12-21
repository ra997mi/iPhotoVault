"""iCloud viewer, step 1: browse only. No test touches the network."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.icloud.viewer import CloudItem


# ---------------------------------------------------------------- safety
def test_vendored_code_has_no_write_endpoints():
    vendor = Path(__file__).resolve().parents[1] / "app" / "vendor"
    text = "\n".join(p.read_text(encoding="utf-8") for p in vendor.rglob("*.py"))
    assert "records/modify" not in text
    assert "delete_photo" not in text
    assert not (vendor / "pyicloud_ipd" / "cmdline.py").exists()


@pytest.mark.parametrize("method,url,ok", [
    ("GET", "https://cvws.icloud-content.com/B/abc", True),
    ("POST", "https://p1-ckdatabasews.icloud.com/database/1/com.apple.photos.cloud/production/private/records/query", True),
    ("POST", "https://setup.icloud.com/setup/ws/1/validate", True),
    ("POST", "https://p1-ckdatabasews.icloud.com/database/1/x/production/private/records/modify", False),
    ("DELETE", "https://example.com/anything", False),
    ("PUT", "https://p1-ckdatabasews.icloud.com/records/query", False),
])
def test_read_only_guard(method, url, ok):
    from app.icloud.viewer import is_read_only_request
    assert is_read_only_request(method, url) is ok


def test_links_stay_out_of_repr():
    item = CloudItem("id1", "IMG_1.HEIC", 10, None, 4, 3, "photo",
                     thumb_url="https://secret/thumb", medium_url="https://secret/med")
    assert "secret" not in repr(item)


def test_newest_first_page_bounds():
    from app.icloud.viewer import page_bounds
    # 250 items, oldest first in iCloud. Newest-first rows 0-99 are iCloud offsets 150-249.
    assert page_bounds(250, 0, 100) == (150, 100)
    assert page_bounds(250, 200, 100) == (0, 50)
    assert page_bounds(250, 250, 100) == (0, 0)
    assert page_bounds(0, 0, 100) == (0, 0)


# ---------------------------------------------------------------- session copy
def _session(tmp_path, apple_id="me@example.com"):
    folder = tmp_path / "Session"
    folder.mkdir()
    (folder / "meexamplecom").write_text("cookies")
    (folder / "meexamplecom.session").write_text("{}")
    return folder


def test_copy_session_copies_the_two_files(tmp_path):
    from app.icloud.viewer import copy_session
    src = _session(tmp_path)
    dst = tmp_path / "ViewerSession" / "1"
    copy_session(src, "me@example.com", dst)
    assert sorted(p.name for p in dst.iterdir()) == ["meexamplecom", "meexamplecom.session"]
    assert (src / "meexamplecom").read_text() == "cookies"        # original untouched


def test_copy_session_without_sign_in(tmp_path):
    from app.icloud.viewer import SessionExpired, copy_session
    (tmp_path / "Session").mkdir()
    with pytest.raises(SessionExpired):
        copy_session(tmp_path / "Session", "me@example.com", tmp_path / "copy")


def test_copy_session_waits_for_a_running_backup(tmp_path):
    from app.icloud.viewer import ViewerBusy, copy_session
    from app.workers.locks import FileLock
    src = _session(tmp_path)
    lock = FileLock(src / ".session.lock")
    assert lock.acquire(0)
    try:
        with pytest.raises(ViewerBusy):
            copy_session(src, "me@example.com", tmp_path / "copy", wait=0.2)
    finally:
        lock.release()


# ---------------------------------------------------------------- badges
def _item(name, size, kind="photo"):
    return CloudItem(name, name, size, datetime(2025, 3, 1, tzinfo=timezone.utc), 4, 3, kind,
                     thumb_url="t", medium_url="m")


def test_badges_match_name_and_size(paths, memory_store):
    from app.services.app_context import bootstrap
    from app.services.badges import BackupIndex
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    a = ctx.accounts.upsert("me@example.com")
    b = ctx.accounts.upsert("sara@example.com")
    for account, path, size, sha in ((a, "Photos\\2025\\2025-03\\IMG_1.HEIC", 100, "a" * 64),
                                     (a, "Photos\\2025\\2025-03\\IMG_2-555.HEIC", 555, "b" * 64),
                                     (b, "Photos\\2025\\2025-03\\IMG_3.HEIC", 300, "c" * 64)):
        ctx.media.record_local_file(account, local_path=path, media_type="photo",
                                    asset_version="original", file_size=size, mtime_ns=1,
                                    sha256=sha, capture_date="2025-03-01")
    index = BackupIndex.for_account(ctx.for_account(a).media)
    assert index.has(_item("IMG_1.HEIC", 100))
    assert index.has(_item("img_1.heic", 100))           # Windows names ignore case
    assert not index.has(_item("IMG_1.HEIC", 101))       # same name, different file
    assert index.has(_item("IMG_2.HEIC", 555))           # icloudpd's name-clash suffix
    assert not index.has(_item("IMG_3.HEIC", 300))       # Sara's file, not this account's
    ctx.close()


# ---------------------------------------------------------------- GUI with a fake library
class FakeLibrary:
    """Stands in for ICloudLibrary: 230 photos in Library, 3 in Hidden."""

    def __init__(self, ctx, *, expired=False):
        self.expired = expired
        self.items = {"all": [_item(f"IMG_{i:04}.HEIC", 1000 + i) for i in range(230)][::-1],
                      "hidden": [_item(f"SECRET_{i}.JPG", 50 + i) for i in range(3)]}
        self.items["all"][0] = _item("VID_9999.MOV", 7777, kind="video")

    def open(self):
        from app.icloud.viewer import SessionExpired
        if self.expired:
            raise SessionExpired("sign in again")

    def albums(self):
        return [("all", "Library"), ("hidden", "Hidden")]

    def count(self, album):
        return len(self.items[album])

    def page(self, album, offset, limit=100):
        return self.items[album][offset:offset + limit]

    def fresh_item(self, album, row, item_id):
        from dataclasses import replace
        self.fresh_calls = getattr(self, "fresh_calls", 0) + 1
        item = self.items[album][row]
        return replace(item, video_url=item.video_url + "?fresh") if item.id == item_id else None

    def fetch(self, url, limit=None):
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QColor, QImage
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(QColor("#3478F6"))
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "JPEG")
        return bytes(data)


pytest.importorskip("PySide6")
from tests.test_gui import gctx, window  # noqa: E402,F401


@pytest.fixture
def fake_library(monkeypatch):
    made = []

    def factory(ctx):
        lib = FakeLibrary(ctx)
        made.append(lib)
        return lib
    monkeypatch.setattr("app.gui.pages.icloud.LIBRARY_FACTORY", factory)
    return made


def test_icloud_page_lists_newest_first_and_pages(gctx, qtbot, window, fake_library):
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    assert page.model.total == 230
    assert page.model.item(0).filename == "VID_9999.MOV"
    page.model.fetchMore(page.model.index(0, 0).parent())
    qtbot.waitUntil(lambda: page.model.rowCount() == 200, timeout=5000)


def test_icloud_page_hidden_album(gctx, qtbot, window, fake_library):
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.album_box.count() == 2, timeout=5000)
    page.album_box.setCurrentIndex(1)
    qtbot.waitUntil(lambda: page.model.rowCount() == 3, timeout=5000)
    assert page.model.item(0).filename.startswith("SECRET_")


def test_icloud_badges_and_filter(gctx, qtbot, window, fake_library):
    a = gctx.accounts.get_by_identifier("me@example.com")["id"]
    gctx.media.record_local_file(a, local_path="Photos\\2025\\2025-03\\IMG_0228.HEIC",
                                 media_type="photo", asset_version="original", file_size=1228,
                                 mtime_ns=1, sha256="d" * 64, capture_date="2025-03-01")
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    assert page.model.in_backup(1)                       # IMG_0228 is row 1 (newest first)
    assert not page.model.in_backup(2)
    qtbot.waitUntil(lambda: len(page._thumbs) >= 10, timeout=5000)
    from tests.test_gui import shot
    shot(win, "icloud")
    page.only_missing.setChecked(True)
    assert page.view.isRowHidden(1)
    assert not page.view.isRowHidden(2)


def test_icloud_page_expired_session(gctx, qtbot, window, monkeypatch):
    monkeypatch.setattr("app.gui.pages.icloud.LIBRARY_FACTORY",
                        lambda ctx: FakeLibrary(ctx, expired=True))
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.sign_in_button.isVisible(), timeout=5000)
    page.sign_in_button.click()
    assert win.current_page() is win.pages["account"]


def test_icloud_item_view(gctx, qtbot, window, fake_library):
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    dialog = page.open_item(1)
    qtbot.waitUntil(lambda: dialog.image.pixmap() is not None and not dialog.image.pixmap().isNull(),
                    timeout=5000)
    assert "IMG_0228.HEIC" in dialog.details.text()
    dialog.close()
    video = page.open_item(0)
    assert video.play_button.isVisible()
    video.close()


# ---------------------------------------------------------------- review fixes
class _Ver:
    def __init__(self, url):
        self.url, self.size, self.type = url, 10, "x"


class _Asset:
    def __init__(self, movie):
        from app.vendor.pyicloud_ipd.item_type import AssetItemType
        from app.vendor.pyicloud_ipd.version_size import AssetVersionSize
        self.id, self.filename, self.size, self.has_asset_date = "AbCdEfGh", "IMG_1.MOV", 99, False
        self.created, self.dimensions = None, (4, 3)
        self.item_type = AssetItemType.MOVIE if movie else AssetItemType.IMAGE
        self.versions = {AssetVersionSize.THUMB: _Ver("https://x/small-video"),
                         AssetVersionSize.MEDIUM: _Ver("https://x/medium-video")}
        self._master_record = {"fields": {
            "resJPEGThumbRes": {"value": {"downloadURL": "https://x/poster-thumb"}},
            "resJPEGMedRes": {"value": {"downloadURL": "https://x/poster-med"}}}}


def test_video_tiles_use_the_jpeg_poster():
    from app.icloud.viewer import _item
    v = _item(_Asset(movie=True))
    assert (v.kind, v.thumb_url, v.medium_url) == ("video", "https://x/poster-thumb", "https://x/poster-med")


class _Ctx:
    def __init__(self, tmp_path, adp=False):
        from types import SimpleNamespace
        self.settings = SimpleNamespace(apple_id="me@example.com", icloud_domain="com",
                                        advanced_data_protection=adp)
        self.paths = SimpleNamespace(root=tmp_path)
        self.account_id = 1
        self.session_dir = _session(tmp_path)


@pytest.mark.parametrize("error,expired", [("PyiCloudFailedLoginException", True),
                                            ("PyiCloudNoStoredPasswordAvailableException", True),
                                            ("PyiCloudConnectionErrorException", False),
                                            ("PyiCloudServiceUnavailableException", False)])
def test_only_a_refused_sign_in_counts_as_expired(tmp_path, monkeypatch, error, expired):
    from app.icloud.viewer import ICloudLibrary, SessionExpired
    from app.vendor.pyicloud_ipd import base, exceptions

    def boom(*a, **k):
        raise getattr(exceptions, error)("x")
    monkeypatch.setattr(base, "PyiCloudService", boom)
    lib = ICloudLibrary(_Ctx(tmp_path))
    with pytest.raises(Exception) as caught:
        lib.open()
    assert isinstance(caught.value, SessionExpired) is expired


def test_badges_with_id7_file_names():
    import base64
    from app.services.badges import BackupIndex
    suffix = base64.b64encode(b"AbCdEfGh").decode()[:7]
    index = BackupIndex({(f"img_1_{suffix}.heic".lower(), 100)})
    item = CloudItem("AbCdEfGh", "IMG_1.HEIC", 100, None, 4, 3, "photo")
    assert index.has(item)


def test_guard_keeps_links_out_of_debug_logs():
    import logging
    from app.icloud.viewer import install_read_only_guard
    install_read_only_guard()
    for name in ("app.vendor", "urllib3", "pyicloud_ipd.http.session"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_copy_reused_while_a_backup_runs(tmp_path):
    from app.icloud.viewer import copy_session
    from app.workers.locks import FileLock
    src = _session(tmp_path)
    dst = tmp_path / "copy"
    copy_session(src, "me@example.com", dst)
    lock = FileLock(src / ".session.lock")
    assert lock.acquire(0)
    try:
        copy_session(src, "me@example.com", dst, wait=0.2)     # no error: the old copy is used
    finally:
        lock.release()
    assert (dst / "meexamplecom.session").exists()


def test_removing_an_account_removes_its_viewer_copy(paths, memory_store, tmp_path):
    from tests.test_accounts_multi import _auth_factory, _service, _with_sara
    ctx, a, b = _with_sara(paths, memory_store, tmp_path)
    copy = paths.root / "ViewerSession" / str(b)
    copy.mkdir(parents=True)
    (copy / "saraexamplecom.session").write_text("{}")
    _service(ctx, memory_store).remove_account(b, auth_factory=_auth_factory(memory_store))
    assert not copy.exists()
    ctx.close()


def test_sign_out_removes_viewer_copy(tmp_path):
    from app.icloud.viewer import forget_viewer_session
    from types import SimpleNamespace
    copy = tmp_path / "ViewerSession" / "3"
    copy.mkdir(parents=True)
    (copy / "x.session").write_text("{}")
    forget_viewer_session(SimpleNamespace(root=tmp_path), 3)
    assert not copy.exists()


def test_failed_thumbnail_is_not_fetched_again(gctx, qtbot, window, monkeypatch):
    calls = []

    class Bad(FakeLibrary):
        def fetch(self, url, limit=None):
            calls.append(url)
            return b"not an image"
    monkeypatch.setattr("app.gui.pages.icloud.LIBRARY_FACTORY", lambda ctx: Bad(ctx))
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    item = page.model.item(1)
    page.thumb(item)
    qtbot.waitUntil(lambda: item.id not in page._pending, timeout=5000)
    n = calls.count(item.thumb_url)
    page.thumb(item)
    assert calls.count(item.thumb_url) == n


def test_adp_accounts_get_a_plain_message(gctx, qtbot, window, fake_library):
    from dataclasses import replace
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    svc = win.ctx.settings_service
    svc.save(replace(svc.load(), advanced_data_protection=True))
    page._show_error(ConnectionError("offline"))
    assert "Access iCloud Data on the Web" in page.notice_text.text()


# ---------------------------------------------------------------- step 2: video playback
def test_video_item_carries_its_stream_link():
    from app.icloud.viewer import _item as make
    assert make(_Asset(movie=True)).video_url == "https://x/medium-video"
    assert make(_Asset(movie=False)).video_url == ""
    assert "medium-video" not in repr(make(_Asset(movie=True)))


def test_fresh_item_rereads_one_row(tmp_path, monkeypatch):
    from app.icloud.viewer import ICloudLibrary
    lib = ICloudLibrary(_Ctx(tmp_path))
    v = _item("VID_1.MOV", 5, kind="video")
    seen = []
    monkeypatch.setattr(lib, "page", lambda album, offset, limit=100: seen.append((album, offset, limit)) or [v])
    assert lib.fresh_item("all", 7, "VID_1.MOV") is v
    assert seen == [("all", 7, 1)]
    assert lib.fresh_item("all", 7, "other") is None


BAD_LINK = "file:///E:/no-such-folder/secret-signed-link.mp4"


@pytest.fixture
def video_dialog(gctx, qtbot, window, monkeypatch):
    from dataclasses import replace

    def factory(ctx):
        lib = FakeLibrary(ctx)
        lib.items["all"][0] = replace(lib.items["all"][0], video_url=BAD_LINK)
        return lib
    monkeypatch.setattr("app.gui.pages.icloud.LIBRARY_FACTORY", factory)
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    return page, page.open_item(0)


def test_video_plays_in_the_window(video_dialog, qtbot):
    page, dialog = video_dialog
    assert dialog.play_button.isVisible()
    dialog.play_button.click()
    assert dialog.player.source().toString() == BAD_LINK
    assert dialog.video.isVisibleTo(dialog)
    assert not dialog.play_button.isVisible()
    for w in (dialog.play_pause, dialog.seek, dialog.time_label, dialog.mute):
        assert w.isVisibleTo(dialog)
    from tests.test_gui import shot
    shot(dialog, "icloud-video")
    dialog.close()


def test_video_error_offers_try_again_without_the_link(video_dialog, qtbot):
    page, dialog = video_dialog
    dialog.play_button.click()
    qtbot.waitUntil(lambda: dialog.retry_button.isVisible(), timeout=10000)
    assert "secret" not in dialog.message.text()
    assert "could not be played" in dialog.message.text()
    dialog.retry_button.click()
    qtbot.waitUntil(lambda: dialog.player.source().toString().endswith("?fresh"), timeout=5000)
    assert page.library.fresh_calls == 1
    dialog.close()


def test_closing_stops_the_video(video_dialog):
    page, dialog = video_dialog
    dialog.play_button.click()
    player = dialog.player
    dialog.close()
    from PySide6.QtMultimedia import QMediaPlayer
    assert player.playbackState() == QMediaPlayer.PlaybackState.StoppedState
    assert player.source().isEmpty()


def test_photos_have_no_play_button(gctx, qtbot, window, fake_library):
    win = window()
    win.show()
    win.go("icloud")
    page = win.pages["icloud"]
    qtbot.waitUntil(lambda: page.model.rowCount() == 100, timeout=5000)
    dialog = page.open_item(1)
    assert not dialog.play_button.isVisibleTo(dialog)
    dialog.close()
