"""Public keys that may sign updates (base64 of the raw 32-byte Ed25519 public key).

Made with scripts/make_update_key.py; the private key is only the GitHub secret
UPDATE_SIGNING_KEY (and the owner's offline copy). With no keys every install is refused.
"""

PUBLIC_KEYS: tuple[str, ...] = (
    "QkZDf8fadIAgfadQrund37vCe+jJ8Y1JFQZnUQ2puws=",
)
