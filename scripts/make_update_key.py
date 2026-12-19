"""Create an Ed25519 key pair for signing updates. Prints to the screen only; writes no file.

Private key (base64, raw 32 bytes): GitHub secret UPDATE_SIGNING_KEY, plus an offline copy.
Public key: PUBLIC_KEYS in app/updates/keys.py.
"""

from __future__ import annotations

import base64
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main(argv: list[str] | None = None) -> int:
    priv = Ed25519PrivateKey.generate()
    raw_priv = priv.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption())
    raw_pub = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print("PRIVATE key (secret). Put it in the GitHub secret UPDATE_SIGNING_KEY and keep an")
    print("offline copy. Never commit it:")
    print(base64.b64encode(raw_priv).decode())
    print()
    print("PUBLIC key. Put it in PUBLIC_KEYS in app/updates/keys.py:")
    print(base64.b64encode(raw_pub).decode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
