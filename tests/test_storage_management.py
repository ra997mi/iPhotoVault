import socket
import threading
import time

import pytest

from app.downloader.throttle_proxy import ThrottleProxy, TokenBucket, host_allowed
from app.paths import AppPaths
from app.services.app_context import bootstrap
from app.services.relocation import RelocationError, relocate
from app.services.sync_engine import SyncEngine, SyncMode
from tests.test_gui import gctx, window  # noqa: F401  (the Change folder dialog test)


@pytest.fixture
def ctx(tmp_path, memory_store, fake_cloud):
    c = bootstrap(AppPaths(tmp_path / "pv"), credentials=memory_store, console_logging=False)
    c.settings_service.update(apple_id="me@example.com", backup_folder=str(tmp_path / "Old"),
                              storage_warning_min_gb=0, storage_warning_percent=1)
    fake_cloud.add("IMG_1.HEIC", "2025-01-01T00:00:00", size=3000, live=True)
    fake_cloud.add("IMG_2.MOV", "2025-02-01T00:00:00", type="video", size=4000)
    SyncEngine(c, engine=fake_cloud.engine).run(SyncMode.FULL)
    yield c
    c.close()


# ---------------------------------------------------------------- relocation
def test_relocate_with_verified_copy(ctx, tmp_path, fake_cloud):
    old = tmp_path / "Old"
    res = relocate(ctx, str(tmp_path / "New"), copy_existing=True)
    assert res.switched and res.copied == 3 and not res.failures
    assert ctx.settings.backup_folder == str(tmp_path / "New")
    assert (tmp_path / "New" / "Photos" / "2025" / "2025-01" / "IMG_1.HEIC").exists()
    assert (old / "Photos" / "2025" / "2025-01" / "IMG_1.HEIC").exists()      # old copy untouched
    after = SyncEngine(ctx, engine=fake_cloud.engine).run(SyncMode.FULL)
    assert after.files_downloaded == 0                                        # nothing re-downloaded
    assert ctx.media.counts_by_status() == {"completed": 3}


def test_relocate_refuses_corrupt_source(ctx, tmp_path):
    f = tmp_path / "Old" / "Videos" / "2025" / "2025-02" / "IMG_2.MOV"
    data = bytearray(f.read_bytes())
    data[-1] ^= 1
    f.write_bytes(bytes(data))
    res = relocate(ctx, str(tmp_path / "New"), copy_existing=True)
    assert not res.switched and len(res.failures) == 1
    assert ctx.settings.backup_folder == str(tmp_path / "Old")


def test_relocate_into_itself_refused(ctx, tmp_path):
    with pytest.raises(RelocationError):
        relocate(ctx, str(tmp_path / "Old" / "Sub"), copy_existing=True)


def test_relocate_without_copy_switches(ctx, tmp_path):
    res = relocate(ctx, str(tmp_path / "Fresh"), copy_existing=False)
    assert res.switched and res.copied == 0


def test_relocate_cancel(ctx, tmp_path):
    cancel = threading.Event()
    cancel.set()
    res = relocate(ctx, str(tmp_path / "New"), copy_existing=True, cancel=cancel)
    assert res.cancelled and not res.switched


# ---------------------------------------------------------------- bandwidth proxy
def test_host_allow_list():
    assert host_allowed("p123-content.icloud.com", 443)
    assert host_allowed("cvws.icloud-content.com", 443)
    assert host_allowed("idmsa.apple.com", 443)
    assert not host_allowed("evil.com", 443)
    assert not host_allowed("icloud.com.evil.com", 443)
    assert not host_allowed("www.icloud.com", 80)


def test_proxy_refuses_other_hosts():
    with ThrottleProxy(100) as proxy:
        s = socket.create_connection(("127.0.0.1", proxy.port))
        s.sendall(b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n\r\n")
        assert s.recv(100).startswith(b"HTTP/1.1 403")
        s.close()
        s = socket.create_connection(("127.0.0.1", proxy.port))
        s.sendall(b"GET http://example.org/ HTTP/1.1\r\n\r\n")
        assert s.recv(100).startswith(b"HTTP/1.1 405")
        s.close()


def test_proxy_listens_on_loopback_only():
    with ThrottleProxy(100) as proxy:
        assert proxy.server.getsockname()[0] == "127.0.0.1"


def test_proxy_tunnels_and_throttles():
    payload = b"x" * 300_000
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        conn, _ = srv.accept()
        conn.recv(10)
        conn.sendall(payload)
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    with ThrottleProxy(100, extra_hosts=("127.0.0.1",)) as proxy:   # 100 KB/s
        s = socket.create_connection(("127.0.0.1", proxy.port))
        s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        assert s.recv(100).startswith(b"HTTP/1.1 200")
        s.sendall(b"go")
        start = time.monotonic()
        got = b""
        while len(got) < len(payload):
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
        elapsed = time.monotonic() - start
        s.close()
    srv.close()
    assert got == payload
    assert elapsed > 1.5          # ~300 KB at 100 KB/s, first second is burst


def test_token_bucket_rate():
    b = TokenBucket(50_000)
    start = time.monotonic()
    for _ in range(10):
        b.take(10_000)
    assert time.monotonic() - start >= 0.9


def test_folder_move_keeps_a_deliberate_pause(gctx, qtbot, window, monkeypatch, tmp_path):
    from app.gui.pages.storage import ChangeFolderDialog
    win = window()
    monkeypatch.setattr(win.client, "state", lambda: {"paused": True})
    sent = []
    monkeypatch.setattr(win.client, "send", lambda cmd, payload=None: sent.append(cmd))
    dialog = ChangeFolderDialog(win, win.pages["storage"])
    dialog.path.setText(str(tmp_path / "New"))
    monkeypatch.setattr("app.gui.pages.storage._RelocateThread.start", lambda self: None)
    dialog._start()
    dialog._failed("stopped")
    assert "resume" not in sent


def test_no_backup_runs_while_the_folder_is_copied(ctx, tmp_path, fake_cloud):
    """The tray can start a backup in the middle of a copy: its new photos would stay behind in
    the old folder. A copy also waits for a backup that is still stopping."""
    from app.services import relocation
    from app.services.errors import Outcome
    from app.workers.locks import FileLock
    outcomes, calls = [], len(fake_cloud.calls())

    def busy_now(i, total, rel):
        if not outcomes:
            def back_up():                  # on its own thread, like the worker's backups
                c = ctx.clone_for_thread()
                try:
                    engine = SyncEngine(c, engine=fake_cloud.engine)
                    engine.lock_wait_s = 0.2
                    outcomes.append(engine.run(SyncMode.INCREMENTAL).outcome)
                finally:
                    c.close()
            t = threading.Thread(target=back_up)
            t.start()
            t.join(30)

    assert relocate(ctx, str(tmp_path / "New"), copy_existing=True, progress=busy_now).switched
    assert outcomes == [Outcome.BUSY] and len(fake_cloud.calls()) == calls

    held, done = threading.Event(), threading.Event()

    def backup_still_stopping():
        lock = FileLock(ctx.session_dir / ".session.lock")
        assert lock.acquire(5)
        held.set()
        done.wait(10)
        lock.release()

    t = threading.Thread(target=backup_still_stopping)
    t.start()
    try:
        assert held.wait(5)
        with pytest.raises(RelocationError, match="backup"):
            relocation.relocate(ctx, str(tmp_path / "Newer"), copy_existing=True, lock_wait_s=0.2)
    finally:
        done.set()
        t.join(10)
    assert ctx.settings.backup_folder == str(tmp_path / "New")
