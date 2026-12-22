"""Keeps passwords, tokens and verification codes out of log output."""

from __future__ import annotations

import logging
import re
import threading

MASK = "***"

_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|session[_-]?token|trust[_-]?token|"
    r"x-apple-[\w-]+|scnt|cookie|set-cookie|authorization|dsweb[\w-]*)"
    r"(\"?'?\s*[:=]\s*\"?'?)"
    r"([^\s\"',;&]+)"
)
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_MFA_CODE = re.compile(
    r"(?i)\b(verification code|security code|mfa code|2fa code|code)(\s*[:=]?\s*)(\d{6})\b"
)
_CLI_PASSWORD = re.compile(r"(?i)(\s(?:-p|--password|--smtp-password)[\s=])(\S+)")
# Apple's signed links open a photo without a sign-in: only the server name stays. Network errors
# name the server and the rest apart ("Max retries exceeded with url: /B/...?o=...&s=...").
_URL = re.compile(r"(?i)\b(https?://)([^\s/?#\"'<>]+)[/?#][^\s\"'<>]+")
_URL_PATH = re.compile(r"(?i)\b(url:\s*)/[^\s\"'<>]+")
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def mask_email(text: str) -> str:
    """j***@example.com - keeps logs useful without writing the full Apple ID."""
    return _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)


class SecretRedactor:
    """Pattern-based redaction plus exact-match redaction of registered secrets."""

    MIN_SECRET_LEN = 4

    def __init__(self, mask_emails: bool = True) -> None:
        self._secrets: set[str] = set()
        self._lock = threading.Lock()
        self.mask_emails = mask_emails

    def register(self, secret: str | None) -> None:
        if secret and len(secret) >= self.MIN_SECRET_LEN:
            with self._lock:
                self._secrets.add(secret)

    def forget(self, secret: str) -> None:
        with self._lock:
            self._secrets.discard(secret)

    def redact(self, text: str) -> str:
        if not text:
            return text
        with self._lock:
            secrets = sorted(self._secrets, key=len, reverse=True)
        for s in secrets:
            text = text.replace(s, MASK)
        text = _URL.sub(lambda m: m.group(1) + (MASK if "@" in m.group(2) else m.group(2))
                        + "/" + MASK, text)
        text = _URL_PATH.sub(lambda m: m.group(1) + "/" + MASK, text)
        text = _CLI_PASSWORD.sub(lambda m: m.group(1) + MASK, text)
        text = _BEARER.sub(lambda m: m.group(1) + " " + MASK, text)  # before key=value
        text = _KEY_VALUE.sub(lambda m: m.group(1) + m.group(2) + MASK, text)
        text = _MFA_CODE.sub(lambda m: m.group(1) + m.group(2) + MASK, text)
        if self.mask_emails:
            text = mask_email(text)
        return text


# Process-wide redactor shared by logging and services that handle secrets.
default_redactor = SecretRedactor()


class RedactingFilter(logging.Filter):
    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        super().__init__()
        self.redactor = redactor or default_redactor

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed format args - still log something safe
            message = str(record.msg)
        record.msg = self.redactor.redact(message)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self.redactor.redact(record.exc_text)
        record.exc_info = None  # use the redacted exc_text instead
        return True
