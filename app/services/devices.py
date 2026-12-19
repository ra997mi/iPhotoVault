"""Camera models found in the library (iCloud does not say which iPhone uploaded what).

Reads only the EXIF Make/Model tags of recent photos, read-only, and records each
model in the devices table with the newest capture date seen.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from app.database.connection import utc_now

log = logging.getLogger(__name__)
MAKE, MODEL = 271, 272


def read_camera(path: Path) -> str | None:
    try:
        from PIL import Image
        try:
            import pi_heif
            pi_heif.register_heif_opener()
        except Exception:
            pass
        with Image.open(path) as im:
            exif = im.getexif()
            make = str(exif.get(MAKE, "")).strip().strip("\x00")
            model = str(exif.get(MODEL, "")).strip().strip("\x00")
    except Exception:
        return None
    if not model:
        return None
    return model if model.lower().startswith(make.lower()) or not make else f"{make} {model}"


def scan_camera_models(ctx, *, limit: int = 3000, cancel: threading.Event | None = None) -> dict[str, int]:
    s = ctx.settings
    if not s.backup_folder:
        return {}
    root = Path(s.backup_folder)
    rows = ctx.media.search(media_types=("photo", "raw"), limit=limit)
    found: dict[str, tuple[int, str | None]] = {}
    for r in rows:
        if cancel and cancel.is_set():
            break
        name = read_camera(root / r["local_path"].replace("\\", "/"))
        if name:
            count, last = found.get(name, (0, None))
            found[name] = (count + 1, max(filter(None, [last, r["capture_date"]]), default=None))
    account = ctx.accounts.get_by_identifier(s.apple_id.lower()) if s.apple_id else None
    if account is None:
        return {k: v[0] for k, v in found.items()}
    with ctx.db.transaction() as c:
        for name, (_, last) in found.items():
            c.execute("INSERT INTO devices(device_name, last_seen, account_id) VALUES (?,?,?) "
                      "ON CONFLICT(account_id, device_name) DO UPDATE SET last_seen=excluded.last_seen",
                      (name, last or utc_now(), account["id"]))
    return {k: v[0] for k, v in found.items()}
