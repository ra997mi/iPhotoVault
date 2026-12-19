"""Copy diagnostics: the status as JSON for asking for help. No passwords, codes or tokens
are in it (it is the same as --status); Apple IDs and the Windows user folder are masked
because people paste this into e-mails and forums."""

from __future__ import annotations

import json
import platform
import re
from pathlib import Path

_EMAIL = re.compile(r"\b([A-Za-z0-9])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def anonymize(text: str) -> str:
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    home = str(Path.home())
    for form in {home, home.replace("\\", "\\\\"), home.replace("\\", "/")}:
        text = re.sub(re.escape(form), lambda _m: "%USERPROFILE%", text, flags=re.IGNORECASE)
    return text


def diagnostics(ctx) -> str:
    from app.main import status
    data = status(ctx)
    data["windows"] = platform.platform()
    return anonymize(json.dumps(data, indent=2, default=str))
