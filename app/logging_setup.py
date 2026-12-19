"""Logging configuration. Every handler passes through the redacting filter."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from app.security.redaction import RedactingFilter, SecretRedactor, default_redactor

LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(process)d %(threadName)s] %(name)s: %(message)s"
_MANAGED_ATTR = "_photovault_handler"


def configure_logging(logs_dir: Path, level: str = "INFO", *, console: bool = True,
                      filename: str = "photovault.log",
                      redactor: SecretRedactor | None = None) -> logging.Logger:
    logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    for h in list(root.handlers):
        if getattr(h, _MANAGED_ATTR, False):
            root.removeHandler(h)
            h.close()

    redacting = RedactingFilter(redactor or default_redactor)
    formatter = logging.Formatter(LOG_FORMAT)

    file_handler = logging.handlers.RotatingFileHandler(
        logs_dir / filename, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    handlers: list[logging.Handler] = [file_handler]
    if console:
        handlers.append(logging.StreamHandler())
    for h in handlers:
        h.addFilter(redacting)
        h.setFormatter(formatter)
        setattr(h, _MANAGED_ATTR, True)
        root.addHandler(h)
    return root
