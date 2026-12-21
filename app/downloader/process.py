"""Runs icloudpd as a separate process and streams its output as events.

- Every command line is checked by the icloudpd guard before launch.
- Output is read in a background thread; complete lines become Events and an
  unfinished line that looks like a prompt becomes a Prompt.
- Everything icloudpd prints is redacted before it reaches PhotoVault's log.
- The child is started without a console window and can be stopped at any time;
  icloudpd writes to temporary files, so a stopped download leaves no partial media.
- It works in a folder of its own that is deleted afterwards: icloudpd writes photo records
  with signed download links into its working folder when it meets a broken one, and its
  one-file program unpacks itself into TEMP and leaves that there when it is stopped.
"""

from __future__ import annotations

import codecs
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Sequence

from app.downloader.process_tree import ProcessTree
from app.icloud.locator import creation_flags
from app.icloud.output_parser import Event, Prompt, detect_prompt, parse_line
from app.security.icloudpd_guard import validate_args
from app.security.redaction import default_redactor

log = logging.getLogger("photovault.icloudpd")

WORK_PREFIX = "pv-icloudpd-"

EventHandler = Callable[[Event], None]
PromptHandler = Callable[[Prompt, str], None]


def _remove_folder(folder: str | Path, wait_s: float = 5.0) -> None:
    """Windows can hold a program's files for a moment after it has ended."""
    deadline = time.monotonic() + wait_s
    while True:
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder) or time.monotonic() > deadline:
            return
        time.sleep(0.1)       # nothing signals that Windows has let go


def remove_leftover_folders() -> None:
    """Delete the working folders of icloudpd runs that ended with a crash of iPhotoVault."""
    for folder in Path(tempfile.gettempdir()).glob(WORK_PREFIX + "*"):
        try:
            if time.time() - folder.stat().st_mtime < 3600:
                continue           # icloudpd may be about to start in it
            # fails while icloudpd runs in it (a sign-in in the window)
            folder = folder.rename(folder.with_name(folder.name + "-old"))
        except OSError:
            continue
        _remove_folder(folder, wait_s=0)


class IcloudpdProcess:

    def __init__(self, command: Sequence[str], args: Sequence[str], *,
                 on_event: EventHandler | None = None, on_prompt: PromptHandler | None = None,
                 env: dict[str, str] | None = None) -> None:
        self.args = validate_args(list(args))
        self.command = list(command)
        self.on_event = on_event or (lambda e: None)
        self.on_prompt = on_prompt or (lambda p, t: None)
        self.env = env
        self._work_dir = ""
        self._tree: ProcessTree | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.returncode: int | None = None
        self.lines: list[str] = []          # redacted transcript (last 2000 lines)
        self._reader: threading.Thread | None = None
        self._stop_requested = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------- lifecycle
    def start(self) -> "IcloudpdProcess":
        env = dict(os.environ if self.env is None else self.env)
        env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                   NO_COLOR="1", TERM="dumb")
        self._work_dir = tempfile.mkdtemp(prefix=WORK_PREFIX)
        env.update(TEMP=self._work_dir, TMP=self._work_dir)
        log.info("Starting icloudpd %s", " ".join(self.args))
        try:
            self.proc = subprocess.Popen(
                [*self.command, *self.args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=env, cwd=self._work_dir, bufsize=0,
                creationflags=creation_flags())
        except OSError:
            _remove_folder(self._work_dir, wait_s=0)
            raise
        self._tree = ProcessTree(self.proc)
        self._reader = threading.Thread(target=self._read_loop, name="icloudpd-reader",
                                        daemon=True)
        self._reader.start()
        return self

    def wait(self, timeout: float | None = None) -> int:
        assert self.proc is not None
        try:
            self.returncode = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.stop()
            raise
        if self._reader:
            self._reader.join(timeout=5)
        return self.returncode

    def wait_exit(self, timeout: float) -> bool:
        """True once icloudpd has exited, False when `timeout` passes. Unlike wait(), a
        timeout never stops the process: this is for watch loops that wake on exit."""
        assert self.proc is not None
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return False
        return True

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    def stop(self, grace_s: float = 5.0) -> None:
        """Stop icloudpd (closes its input first so a waiting prompt ends cleanly)."""
        self._stop_requested = True
        if not self.proc or self.proc.poll() is not None:
            return
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self._tree.kill()
            self.proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=grace_s)
        except OSError:
            pass

    def send_line(self, text: str) -> None:
        """Answer a prompt (verification code or device letter). Never logged."""
        if not self.proc or not self.proc.stdin or self.proc.poll() is not None:
            raise RuntimeError("icloudpd is not waiting for input")
        default_redactor.register(text.strip())
        self.proc.stdin.write((text.strip() + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    # ------------------------------------------------------------- reading
    def _emit_line(self, line: str) -> None:
        clean = default_redactor.redact(line.rstrip("\r\n"))
        with self._lock:
            self.lines.append(clean)
            if len(self.lines) > 2000:
                del self.lines[:500]
        if clean.strip():
            log.info("icloudpd | %s", clean)
        try:
            self.on_event(parse_line(line))
        except Exception:  # a broken handler must not kill the reader
            log.exception("Event handler failed")

    def _read_loop(self) -> None:
        try:
            self._read_output()
        finally:       # the output ends when the last process that could write to it is gone
            self.proc.wait()
            self._tree.close()
            _remove_folder(self._work_dir)

    def _read_output(self) -> None:
        assert self.proc and self.proc.stdout
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        stdout = self.proc.stdout  # unbuffered: read() returns whatever is available
        buf = ""
        while True:
            try:
                chunk = stdout.read(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            buf += decoder.decode(chunk)
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                self._emit_line(line)
            if buf:
                prompt = detect_prompt(buf)
                if prompt is not None:
                    # A prompt has no newline; whatever icloudpd prints after our answer
                    # must start a fresh line, so the prompt text is consumed here.
                    text, buf = buf, ""
                    self._emit_line(text)
                    try:
                        self.on_prompt(prompt, default_redactor.redact(text))
                    except Exception:
                        log.exception("Prompt handler failed")
        buf += decoder.decode(b"", final=True)
        if buf.strip():
            self._emit_line(buf)
