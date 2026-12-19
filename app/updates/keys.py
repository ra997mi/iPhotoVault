"""Public keys that may sign updates (base64 of the raw 32-byte Ed25519 public key).

Empty until the owner runs scripts/make_update_key.py and pastes the public key here.
With no keys every install is refused.
"""

PUBLIC_KEYS: tuple[str, ...] = ()
