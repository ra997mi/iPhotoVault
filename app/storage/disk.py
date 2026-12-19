"""Backup destination checks: present, writable, enough free space."""

from __future__ import annotations

import enum
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

GB = 1024 ** 3


class DestinationState(str, enum.Enum):
    OK = "ok"
    LOW_SPACE = "low_space"
    NOT_CONFIGURED = "not_configured"
    MISSING = "missing"          # e.g. external drive unplugged
    NOT_A_DIRECTORY = "not_a_directory"
    NOT_WRITABLE = "not_writable"


@dataclass(frozen=True)
class DestinationStatus:
    state: DestinationState
    path: str
    total_bytes: int = 0
    free_bytes: int = 0
    message: str = ""

    @property
    def usable(self) -> bool:
        return self.state in (DestinationState.OK, DestinationState.LOW_SPACE)

def _drive_present(path: Path) -> bool:
    anchor = Path(path.anchor) if path.anchor else None
    return anchor is None or anchor.exists()


def check_destination(path: str | None, *, warn_percent: float = 10.0,
                      warn_min_bytes: int = 20 * GB, create: bool = False) -> DestinationStatus:
    if not path:
        return DestinationStatus(DestinationState.NOT_CONFIGURED, "",
                                 message="Choose a backup folder in Settings.")
    p = Path(path)
    if not _drive_present(p):
        return DestinationStatus(DestinationState.MISSING, path,
                                 message="The backup drive is not connected.")
    if not p.exists():
        if not create:
            return DestinationStatus(DestinationState.MISSING, path,
                                     message="The backup folder does not exist.")
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return DestinationStatus(DestinationState.NOT_WRITABLE, path,
                                     message=f"Cannot create the backup folder ({exc.strerror}).")
    if not p.is_dir():
        return DestinationStatus(DestinationState.NOT_A_DIRECTORY, path,
                                 message="The backup location is a file, not a folder.")
    probe = p / f".photovault-write-test-{uuid.uuid4().hex[:8]}"
    try:
        with open(probe, "xb") as fh:
            fh.write(b"ok")
        os.unlink(probe)
    except OSError as exc:
        return DestinationStatus(DestinationState.NOT_WRITABLE, path,
                                 message=f"iPhotoVault cannot write to the backup folder ({exc.strerror}).")
    usage = shutil.disk_usage(p)
    low = usage.free < warn_min_bytes or (usage.total and usage.free / usage.total * 100 < warn_percent)
    if low:
        return DestinationStatus(DestinationState.LOW_SPACE, path, usage.total, usage.free,
                                 message="The backup drive is almost full.")
    return DestinationStatus(DestinationState.OK, path, usage.total, usage.free)


