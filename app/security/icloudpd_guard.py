"""Safety guard for icloudpd command lines.

icloudpd has options that delete photos from iCloud, open a network listener,
or put the Apple ID password on the command line (visible to other processes).
PhotoVault must never pass any of them. Every icloudpd invocation is checked
here before it is started; a forbidden option raises instead of running.
"""

from __future__ import annotations

import re
from typing import Iterable, Sequence

# Options that can delete or move media in iCloud or locally.
DESTRUCTIVE_OPTIONS = {
    "--auto-delete", "--delete-after-download", "--keep-icloud-recent-days",
    "--delete-list", "--delete-list-allow-undated", "--delete-list-max",
    "--prune-orphans", "--prune-orphans-adopt-existing",
}
# Options that expose a network listener (the web UI binds 0.0.0.0 by default).
NETWORK_OPTIONS = {"--webui-api", "--webui-host"}
# Options that would put secrets on the command line or run external code.
SECRET_OPTIONS = {"-p", "--password", "--smtp-password", "--smtp-username", "--notification-script"}
# Options that can silently produce an incomplete library listing.
INCOMPLETE_OPTIONS = {"--ignore-indexing-state"}
# Options that modify downloaded originals (PhotoVault never alters originals).
MODIFYING_OPTIONS = {"--set-exif-datetime"}

FORBIDDEN_OPTIONS = (DESTRUCTIVE_OPTIONS | NETWORK_OPTIONS | SECRET_OPTIONS | INCOMPLETE_OPTIONS
                     | MODIFYING_OPTIONS)
FORBIDDEN_PROVIDER_VALUES = {
    "--password-provider": {"parameter", "webui"},
    "--mfa-provider": {"webui"},
}

_VERSION_RE = re.compile(r"version:\s*(\d+)\.(\d+)\.(\d+)", re.IGNORECASE)
# Oldest icloudpd release whose options this guard and the integration were checked against.
MIN_SUPPORTED_VERSION = (1, 36, 0)


class UnsafeIcloudpdArgument(ValueError):
    pass


def _option_name(token: str) -> str:
    return token.split("=", 1)[0] if token.startswith("--") else token


def validate_args(args: Sequence[str]) -> list[str]:
    """Raise UnsafeIcloudpdArgument if any forbidden option is present; return args unchanged."""
    tokens = list(args)
    for i, token in enumerate(tokens):
        if not token.startswith("-"):
            continue
        name = _option_name(token)
        if name in FORBIDDEN_OPTIONS:
            raise UnsafeIcloudpdArgument(f"icloudpd option {name} is not allowed in iPhotoVault")
        if name in FORBIDDEN_PROVIDER_VALUES:
            if "=" in token:
                values: Iterable[str] = [token.split("=", 1)[1]]
            else:
                values = []
                for nxt in tokens[i + 1:]:
                    if nxt.startswith("-"):
                        break
                    values.append(nxt)
            bad = FORBIDDEN_PROVIDER_VALUES[name] & {v.strip().lower() for v in values}
            if bad:
                raise UnsafeIcloudpdArgument(f"{name} {', '.join(sorted(bad))} is not allowed")
    return tokens


def parse_version(output: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.search(output or "")
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def is_supported_version(version: tuple[int, int, int] | None) -> bool:
    return version is not None and version >= MIN_SUPPORTED_VERSION
