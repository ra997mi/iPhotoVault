"""Read GitHub release data and decide whether a newer, installable release exists."""
from __future__ import annotations

import re
from dataclasses import dataclass

RELEASES_API = "https://api.github.com/repos/ra997mi/iPhotoVault/releases/latest"
DOWNLOAD_PREFIX = "https://github.com/ra997mi/iPhotoVault/releases/download/"

_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_SUMS = "SHA256SUMS.txt"
_SIG = "SHA256SUMS.txt.sig"


def parse_version(tag: str) -> tuple[int, int, int] | None:
    m = _TAG.match(tag) if isinstance(tag, str) else None
    return tuple(int(g) for g in m.groups()) if m else None  # type: ignore[return-value]


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    page_url: str
    setup_url: str
    setup_name: str
    sums_url: str
    sig_url: str


def latest_release(payload: dict, current: str) -> Release | None:
    """Return the release if it is newer than `current` and fully signed, else None."""
    try:
        if payload.get("draft") or payload.get("prerelease"):
            return None
        tag = payload.get("tag_name")
        found = parse_version(tag)
        have = parse_version("v" + current)
        if found is None or have is None or found <= have:
            return None
        version = tag[1:]
        setup_name = f"iPhotoVault-Setup-{version}.exe"
        urls: dict[str, str] = {}
        for asset in payload.get("assets") or []:
            url = asset.get("browser_download_url")
            if isinstance(url, str) and url.startswith(DOWNLOAD_PREFIX):
                urls[asset.get("name")] = url
        if not all(n in urls for n in (setup_name, _SUMS, _SIG)):
            return None
        return Release(
            version=version,
            notes=str(payload.get("body") or ""),
            page_url=str(payload.get("html_url") or ""),
            setup_url=urls[setup_name],
            setup_name=setup_name,
            sums_url=urls[_SUMS],
            sig_url=urls[_SIG],
        )
    except (AttributeError, TypeError):
        return None
