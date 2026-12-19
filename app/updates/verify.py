"""Prove an update download is the owner's build.

SHA256SUMS.txt is signed with Ed25519 (SHA256SUMS.txt.sig, base64); the Setup is installed only
when its name and SHA-256 are listed in a correctly signed SHA256SUMS.txt.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Sequence
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.updates.keys import PUBLIC_KEYS

_LINE = re.compile(r"^([0-9a-f]{64})  (\S.*)$")


class VerifyError(Exception):
    """The update cannot be proven genuine. The message is user-facing English."""


def _load_key(key_b64: str) -> Ed25519PublicKey | None:
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(key_b64, validate=True))
    except (ValueError, binascii.Error):
        return None


def verify_sums(sums: bytes, sig_b64: str, keys: Sequence[str] = PUBLIC_KEYS) -> dict[str, str]:
    """Check the signature over the exact bytes, then return {file name: sha256}."""
    if not keys:
        raise VerifyError("This copy has no update key")
    try:
        sig = base64.b64decode(sig_b64.strip(), validate=True)
    except (ValueError, binascii.Error):
        raise VerifyError("The update signature is not valid") from None
    if len(sig) != 64:
        raise VerifyError("The update signature is not valid")
    for key_b64 in keys:
        key = _load_key(key_b64)
        if key is None:
            continue
        try:
            key.verify(sig, sums)
            break
        except InvalidSignature:
            continue
    else:
        raise VerifyError("The update signature does not match this copy's update key")
    return _parse(sums)


def _parse(sums: bytes) -> dict[str, str]:
    try:
        text = sums.decode("utf-8")
    except UnicodeDecodeError:
        raise VerifyError("The update checksum list is malformed") from None
    result: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _LINE.match(line)
        if not m:
            raise VerifyError("The update checksum list is malformed")
        result[m.group(2)] = m.group(1)
    return result


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_setup(path: Path, sums: dict[str, str], expected_name: str) -> None:
    """Raise VerifyError unless this file is the expected one and its hash is listed."""
    if path.name != expected_name:
        raise VerifyError("The downloaded file has an unexpected name")
    expected = sums.get(expected_name)
    if expected is None:
        raise VerifyError("The downloaded file is not in the signed checksum list")
    if sha256_file(path) != expected:
        raise VerifyError("The downloaded file does not match its signed checksum")
