"""Write SHA256SUMS.txt and SHA256SUMS.txt.sig for the release files in a folder.

Usage: python scripts/sign_release.py <dist dir>
The private key (base64, raw 32 bytes) comes from the environment variable UPDATE_SIGNING_KEY.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PATTERNS = ("iPhotoVault-Setup-*.exe", "iPhotoVault-*-portable.zip")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: sign_release.py <dist dir>", file=sys.stderr)
        return 2
    key_b64 = os.environ.get("UPDATE_SIGNING_KEY", "").strip()
    if not key_b64:
        print("UPDATE_SIGNING_KEY is not set; cannot sign the release.", file=sys.stderr)
        return 1
    try:
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key_b64, validate=True))
    except (ValueError, binascii.Error):
        print("UPDATE_SIGNING_KEY is not a valid base64 Ed25519 private key.", file=sys.stderr)
        return 1
    folder = Path(args[0])
    files = sorted({p for pattern in PATTERNS for p in folder.glob(pattern)})
    if not files:
        print(f"No release files found in {folder}.", file=sys.stderr)
        return 1
    lines = []
    for p in files:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        lines.append(f"{h.hexdigest()}  {p.name}\n")
    sums = "".join(lines).encode("utf-8")
    (folder / "SHA256SUMS.txt").write_bytes(sums)
    (folder / "SHA256SUMS.txt.sig").write_text(
        base64.b64encode(key.sign(sums)).decode() + "\n", encoding="ascii")
    print(f"Signed {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
