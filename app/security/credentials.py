"""Secret storage.

Order of preference:
1. Windows Credential Manager (through the `keyring` library's WinVault backend).
2. DPAPI-encrypted files in %LOCALAPPDATA%\\PhotoVault\\Secrets (Windows only).

PhotoVault refuses to fall back to anything that would store secrets in
plaintext. Secrets never go into SQLite, settings, logs or command lines.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path
from typing import Protocol

from app.security import dpapi
from app.security.redaction import SecretRedactor, default_redactor

log = logging.getLogger(__name__)

SERVICE_NAME = "PhotoVault"
# icloudpd (pyicloud_ipd/utils.py, KEYRING_SYSTEM) reads the Apple ID password from this
# Credential Manager entry, with the Apple ID as the user name. Storing the password here
# lets icloudpd sign in without the password ever appearing on a command line or pipe.
ICLOUDPD_KEYRING_SERVICE = "pyicloud://icloud-password"
_DPAPI_ENTROPY = b"PhotoVault/credential-store/v1"
# Windows Credential Manager blob limit is 5 * 512 bytes (stored as UTF-16).
MAX_SECRET_CHARS = 1200

_INSECURE_MODULES = {"keyring.backends.fail", "keyring.backends.null"}
_INSECURE_CLASSES = {"PlaintextKeyring", "UncryptedFileKeyring", "EncryptedKeyring"}


class CredentialError(Exception):
    pass


class InsecureBackendError(CredentialError):
    pass


class CredentialStore(Protocol):
    backend_name: str

    def set_secret(self, name: str, secret: str) -> None: ...
    def get_secret(self, name: str) -> str | None: ...
    def delete_secret(self, name: str) -> bool: ...


def normalize_apple_id(apple_id: str) -> str:
    return apple_id.strip().lower()


def apple_id_secret_name(apple_id: str) -> str:
    """User name of the Apple ID password entry (in the icloudpd keyring service)."""
    return normalize_apple_id(apple_id)


def apple_id_reference(apple_id: str) -> str:
    """What the database stores instead of the password: where to find it."""
    return f"{ICLOUDPD_KEYRING_SERVICE}/{normalize_apple_id(apple_id)}"


def _validate(name: str, secret: str) -> None:
    if not name or len(name) > 200:
        raise CredentialError("Invalid credential name")
    if not isinstance(secret, str) or not secret:
        raise CredentialError("Refusing to store an empty secret")
    if len(secret) > MAX_SECRET_CHARS:
        raise CredentialError("Secret is too long for Windows Credential Manager")


def is_secure_backend(backend: object) -> bool:
    cls = type(backend)
    if cls.__module__.startswith("keyring.backends.chainer"):
        return any(is_secure_backend(b) for b in getattr(backend, "backends", []))
    if cls.__module__ in _INSECURE_MODULES or cls.__name__ in _INSECURE_CLASSES:
        return False
    try:
        return float(getattr(cls, "priority", 0)) > 0
    except Exception:  # backend reports itself unusable
        return False


class KeyringCredentialStore:
    """Windows Credential Manager on Windows (also works with macOS/Linux keychains for development)."""

    def __init__(self, backend: object | None = None, *, service: str = SERVICE_NAME,
                 redactor: SecretRedactor | None = None) -> None:
        import keyring

        self._backend = backend or keyring.get_keyring()
        if not is_secure_backend(self._backend):
            raise InsecureBackendError(
                f"Keyring backend {type(self._backend).__name__} is not a secure store")
        self._service = service
        self._redactor = redactor or default_redactor
        self.backend_name = f"keyring:{type(self._backend).__name__}"

    def set_secret(self, name: str, secret: str) -> None:
        _validate(name, secret)
        self._redactor.register(secret)
        self._backend.set_password(self._service, name, secret)

    def get_secret(self, name: str) -> str | None:
        value = self._backend.get_password(self._service, name)
        if value:
            self._redactor.register(value)
        return value

    def delete_secret(self, name: str) -> bool:
        from keyring.errors import PasswordDeleteError

        try:
            self._backend.delete_password(self._service, name)
            return True
        except PasswordDeleteError:
            return False


class DpapiCredentialStore:
    """Encrypted per-user files; the fallback when Credential Manager is unavailable."""

    backend_name = "dpapi-file"

    def __init__(self, secrets_dir: Path, *, redactor: SecretRedactor | None = None,
                 protect=None, unprotect=None) -> None:
        self._protect = protect or dpapi.protect
        self._unprotect = unprotect or dpapi.unprotect
        if protect is None and not dpapi.is_available():
            raise CredentialError("DPAPI is only available on Windows")
        self._dir = secrets_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._redactor = redactor or default_redactor

    def _path(self, name: str) -> Path:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()
        return self._dir / f"{digest}.bin"

    def set_secret(self, name: str, secret: str) -> None:
        _validate(name, secret)
        self._redactor.register(secret)
        blob = self._protect(secret.encode("utf-8"), _DPAPI_ENTROPY)
        path = self._path(name)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    def get_secret(self, name: str) -> str | None:
        path = self._path(name)
        if not path.exists():
            return None
        value = self._unprotect(path.read_bytes(), _DPAPI_ENTROPY).decode("utf-8")
        self._redactor.register(value)
        return value

    def delete_secret(self, name: str) -> bool:
        path = self._path(name)
        if path.exists():
            path.unlink()
            return True
        return False


class MemoryCredentialStore:
    """In-memory store for tests. Never used by the application itself."""

    backend_name = "memory"

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        self._data: dict[str, str] = {}
        self._redactor = redactor or default_redactor

    def set_secret(self, name: str, secret: str) -> None:
        _validate(name, secret)
        self._redactor.register(secret)
        self._data[name] = secret

    def get_secret(self, name: str) -> str | None:
        return self._data.get(name)

    def delete_secret(self, name: str) -> bool:
        return self._data.pop(name, None) is not None


def create_apple_password_store() -> CredentialStore | None:
    """Credential Manager entry that icloudpd itself reads. None if unavailable."""
    try:
        return KeyringCredentialStore(service=ICLOUDPD_KEYRING_SERVICE)
    except Exception as exc:
        log.warning("Credential Manager unavailable for the Apple ID (%s)", type(exc).__name__)
        return None


def create_default_store(secrets_dir: Path) -> CredentialStore:
    try:
        store = KeyringCredentialStore()
        log.info("Using secret store %s", store.backend_name)
        return store
    except InsecureBackendError as exc:
        log.warning("%s", exc)
    except Exception as exc:  # keyring import/backend failure
        log.warning("Credential Manager unavailable: %s", type(exc).__name__)
    if sys.platform == "win32":
        log.info("Falling back to DPAPI-encrypted secret files")
        return DpapiCredentialStore(secrets_dir)
    raise InsecureBackendError(
        "No secure credential store is available. iPhotoVault will not store "
        "secrets in plaintext.")
