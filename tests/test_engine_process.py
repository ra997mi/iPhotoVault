"""icloudpd.exe is a one-file program: a small launcher that starts the real icloudpd as a
second process. Both must end with the backup, and with iPhotoVault itself."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app.downloader.process import IcloudpdProcess
from app.icloud.output_parser import Ev

ROOT = Path(__file__).resolve().parents[1]
# The launcher prints the pid of the "real" icloudpd, which then runs until it is killed.
LAUNCHER = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(120)']); print(p.pid, flush=True); p.wait()")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows processes")


class Watched:
    """A process by its pid; ended() waits for it (an open handle keeps the pid from reuse)."""

    def __init__(self, pid: int) -> None:
        import ctypes
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.OpenProcess.restype = ctypes.c_void_p
        self.handle = ctypes.c_void_p(self.k32.OpenProcess(0x00100000 | 0x0001, False, pid))
        assert self.handle.value

    def ended(self, seconds: float) -> bool:
        return self.k32.WaitForSingleObject(self.handle, int(seconds * 1000)) == 0

    def clean_up(self) -> None:
        self.k32.TerminateProcess(self.handle, 1)
        self.k32.CloseHandle(self.handle)


@windows_only
def test_stop_also_ends_the_program_behind_the_launcher():
    pids = []
    proc = IcloudpdProcess([sys.executable, "-c", LAUNCHER], [])
    import threading
    ready = threading.Event()
    proc.on_event = lambda ev: (pids.append(int(ev.message)), ready.set())
    proc.start()
    assert ready.wait(20)
    real = Watched(pids[0])
    try:
        assert not real.ended(0)
        proc.stop()
        assert real.ended(5)
    finally:
        real.clean_up()


@windows_only
def test_icloudpd_ends_when_iphotovault_is_killed():
    app = ("import sys, threading; from app.downloader.process import IcloudpdProcess\n"
           f"p = IcloudpdProcess([sys.executable, '-c', {LAUNCHER!r}], [],\n"
           "    on_event=lambda ev: print(ev.message, flush=True)).start()\n"
           "threading.Event().wait(120)")
    parent = subprocess.Popen([sys.executable, "-c", app], cwd=ROOT, stdout=subprocess.PIPE, text=True)
    real = Watched(int(parent.stdout.readline()))
    try:
        assert not real.ended(0)
        parent.kill()                      # like Task Manager, or a crash
        parent.wait(10)
        assert real.ended(5)
    finally:
        parent.kill()
        real.clean_up()


def test_icloudpds_own_error_file_is_not_left_behind(tmp_path, monkeypatch):
    """For an item with a broken record icloudpd writes icloudpd-photo-error.json, with signed
    download links, into its working folder."""
    monkeypatch.chdir(tmp_path)
    code = ("import os, json; open('icloudpd-photo-error.json', 'w').write('signed link'); "
            "print(json.dumps(os.getcwd()))")
    seen = []
    proc = IcloudpdProcess([sys.executable, "-c", code], [], on_event=seen.append).start()
    assert proc.wait(30) == 0
    folder = json.loads(seen[0].message)
    assert Path(folder) != tmp_path and not os.path.exists(folder)
    assert list(tmp_path.iterdir()) == []


def test_ids_and_events_still_arrive():
    seen = []
    code = "print('2026-12-22 10:00:00 INFO     All photos and videos have been downloaded')"
    IcloudpdProcess([sys.executable, "-c", code], [], on_event=seen.append).start().wait(30)
    assert [ev.kind for ev in seen] == [Ev.ALL_DONE]


def test_folders_left_by_a_crash_are_removed_unless_in_use(tmp_path, monkeypatch):
    from app.downloader import process
    monkeypatch.setattr(process.tempfile, "tempdir", str(tmp_path))
    old = tmp_path / "pv-icloudpd-old"
    old.mkdir()
    (old / "icloudpd-photo-error.json").write_text("signed link")
    os.utime(old, (1, 1))
    starting = tmp_path / "pv-icloudpd-new"     # icloudpd is about to be started in it
    starting.mkdir()
    other = tmp_path / "somebody-elses"
    other.mkdir()
    runs = threading.Event()            # Windows holds the folder only once the program runs
    proc = IcloudpdProcess([sys.executable, "-c", "print('ready', flush=True); input()"], [],
                           on_event=lambda ev: runs.set()).start()
    try:
        assert runs.wait(30)
        used = next(p for p in tmp_path.glob("pv-icloudpd-*") if p not in (old, starting))
        process.remove_leftover_folders()
        assert not old.exists() and other.exists() and starting.exists()
        os.utime(used, (1, 1))                  # a sign-in window left open for a long time
        process.remove_leftover_folders()
        if sys.platform == "win32":
            assert used.exists() and proc.running
    finally:
        proc.stop()
        proc.wait(10)
