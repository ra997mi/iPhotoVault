"""Install kind, JSON fetch and cancellable download (no real network)."""
from __future__ import annotations

import threading

import pytest
import requests

from app import __version__
from app.updates.download import (
    DownloadCancelled,
    DownloadError,
    UpdateCheckError,
    download,
    fetch_json,
    install_kind,
)


class FakeResponse:
    def __init__(self, status=200, body=None, chunks=(), headers=None, fail_after=None):
        self.status_code = status
        self._body = body
        self._chunks = list(chunks)
        self.headers = headers or {}
        self._fail_after = fail_after

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    def iter_content(self, chunk_size=1):
        for i, c in enumerate(self._chunks):
            if self._fail_after is not None and i >= self._fail_after:
                raise OSError("disk full")
            yield c

    def close(self):
        pass


def test_install_kind(tmp_path):
    exe = tmp_path / "PhotoVault.exe"
    assert install_kind(exe, frozen=False) == "source"
    assert install_kind(exe, frozen=True) == "portable"
    (tmp_path / "unins000.exe").write_bytes(b"x")
    assert install_kind(exe, frozen=True) == "installed"


@pytest.mark.parametrize("resp", [
    FakeResponse(403, {}),
    FakeResponse(500, {}),
    FakeResponse(200, ValueError("not json")),
    requests.Timeout("slow"),
    requests.ConnectionError("down"),
])
def test_fetch_json_errors(resp):
    def get(url, **kw):
        if isinstance(resp, Exception):
            raise resp
        return resp
    with pytest.raises(UpdateCheckError):
        fetch_json("https://example.invalid/x", get=get)


def test_fetch_json_ok_and_headers():
    seen = {}

    def get(url, **kw):
        seen.update(kw)
        return FakeResponse(200, {"a": 1})
    assert fetch_json("https://example.invalid/x", get=get) == {"a": 1}
    assert seen["headers"]["User-Agent"] == f"iPhotoVault/{__version__}"
    assert seen["headers"]["Accept"] == "application/vnd.github+json"


def test_fetch_json_non_object():
    with pytest.raises(UpdateCheckError):
        fetch_json("u", get=lambda url, **kw: FakeResponse(200, [1]))


def test_download_complete(tmp_path):
    dest = tmp_path / "sub" / "Setup.exe"
    chunks = [b"abc", b"def", b"g"]
    calls = []
    seen = {}

    def get(url, **kw):
        seen.update(kw)
        return FakeResponse(200, chunks=chunks, headers={"Content-Length": "7"})
    out = download("u", dest, cancel=threading.Event(),
                   progress=lambda d, t: calls.append((d, t)), get=get)
    assert out == dest and dest.read_bytes() == b"abcdefg"
    assert calls[-1] == (7, 7)
    assert seen["stream"] is True
    assert seen["headers"]["User-Agent"] == f"iPhotoVault/{__version__}"
    assert list(dest.parent.iterdir()) == [dest]


def test_download_replaces_existing_only_when_complete(tmp_path):
    dest = tmp_path / "Setup.exe"
    dest.write_bytes(b"old")
    with pytest.raises(DownloadError):
        download("u", dest, cancel=threading.Event(), progress=lambda d, t: None,
                 get=lambda url, **kw: FakeResponse(200, chunks=[b"a", b"b"], fail_after=1))
    assert dest.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["Setup.exe"]
    download("u", dest, cancel=threading.Event(), progress=lambda d, t: None,
             get=lambda url, **kw: FakeResponse(200, chunks=[b"new"]))
    assert dest.read_bytes() == b"new"


def test_download_cancel_and_failure_leave_nothing(tmp_path):
    dest = tmp_path / "Setup.exe"
    cancel = threading.Event()

    def on_progress(done, total):
        cancel.set()
    with pytest.raises(DownloadCancelled):
        download("u", dest, cancel=cancel, progress=on_progress,
                 get=lambda url, **kw: FakeResponse(200, chunks=[b"a", b"b", b"c"]))
    assert list(tmp_path.iterdir()) == []

    with pytest.raises(DownloadError):
        download("u", dest, cancel=threading.Event(), progress=lambda d, t: None,
                 get=lambda url, **kw: FakeResponse(200, chunks=[b"a", b"b"], fail_after=1))
    assert list(tmp_path.iterdir()) == []


def test_download_http_error_and_network_error(tmp_path):
    dest = tmp_path / "Setup.exe"
    with pytest.raises(DownloadError):
        download("u", dest, cancel=threading.Event(), progress=lambda d, t: None,
                 get=lambda url, **kw: FakeResponse(404))

    def boom(url, **kw):
        raise requests.ConnectionError("x")
    with pytest.raises(DownloadError):
        download("u", dest, cancel=threading.Event(), progress=lambda d, t: None, get=boom)
    assert list(tmp_path.iterdir()) == []
