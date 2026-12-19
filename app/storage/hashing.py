"""SHA-256 hashing for integrity verification and duplicate detection."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Callable

CHUNK_SIZE = 1024 * 1024
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def is_sha256_hex(value: str | None) -> bool:
    return bool(value) and bool(_HEX64.match(value))  # type: ignore[arg-type]


def sha256_file(path: Path, *, progress: Callable[[int], None] | None = None,
                should_cancel: Callable[[], bool] | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            if should_cancel and should_cancel():
                raise InterruptedError("Hashing cancelled")
            h.update(chunk)
            if progress:
                progress(len(chunk))
    return h.hexdigest()


