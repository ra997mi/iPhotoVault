"""Runs icloudpd as a separate process and streams its output as events.

- Every command line is checked by the icloudpd guard before launch.
- Output is read in a background thread; complete lines become Events and an
  unfinished line that looks like a prompt becomes a Prompt.
- Everything icloudpd prints is redacted before it reaches PhotoVault's log.
- The child is started without a console window and can be stopped at any time;
  icloudpd writes to temporary files, so a stopped download leaves no partial media.
"""

from __future__ import annotations

import codecs
import logging
import os
import subprocess
import threading
from typing import Callable, Sequence

from app.icloud.locator import creation_flags
from app.icloud.output_parser import Event, Prompt, detect_prompt, parse_line
from app.security.icloudpd_guard import validate_args
from app.security.redaction import default_redactor

log = logging.getLogger("photovault.icloudpd")

EventHandler = Callable[[Event], None]
PromptHandler = Callable[[Prompt, str], None]


class IcloudpdProcess:

    def __init__(self, command: Sequence[str], args: Sequence[str], *,
                 on_event: EventHandler | None = None, on_prompt: PromptHandler | None = None,
                 env: dict[str, str] | None = None, cwd: str | None = None) -> None:
        self.args = validate_args(list(args))
        self.command = list(command)
        self.on_event = on_event or (lambda e: None)
        self.on_prompt = on_prompt or (lambda p, t: None)
        self.env = env
        self.cwd = cwd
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
        log.info("Starting icloudpd %s", " ".join(self.args))
        self.proc = subprocess.Popen(
            [*self.command, *self.args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, env=env, cwd=self.cwd, bufsize=0,
            creationflags=creation_flags())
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
            self.proc.terminate()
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
