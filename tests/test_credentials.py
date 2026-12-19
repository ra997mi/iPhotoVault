import sys

import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from app.database.repositories import AccountRepository
from app.security import dpapi
from app.security.credentials import (ICLOUDPD_KEYRING_SERVICE, CredentialError,
                                      DpapiCredentialStore, InsecureBackendError,
                                      KeyringCredentialStore, apple_id_reference,
                                      is_secure_backend)
from app.services.account_service import AccountService


class FakeSecureKeyring(KeyringBackend):
    priority = 5

    def __init__(self):
        super().__init__()
        self.data = {}

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def get_password(self, service, username):
        return self.data.get((service, username))

    def delete_password(self, service, username):
        if (service, username) not in self.data:
            raise PasswordDeleteError
        del self.data[(service, username)]


def test_keyring_store_round_trip(redactor):
    backend = FakeSecureKeyring()
    store = KeyringCredentialStore(backend, redactor=redactor)
    store.set_secret("apple-id-password:a@b.com", "s3cret-pass")
    assert store.get_secret("apple-id-password:a@b.com") == "s3cret-pass"
    assert backend.data[("PhotoVault", "apple-id-password:a@b.com")] == "s3cret-pass"
    assert store.delete_secret("apple-id-password:a@b.com")
    assert not store.delete_secret("apple-id-password:a@b.com")


def test_insecure_backends_refused():
    from keyring.backends import fail, null
    assert not is_secure_backend(fail.Keyring())
    assert not is_secure_backend(null.Keyring())
    with pytest.raises(InsecureBackendError):
        KeyringCredentialStore(fail.Keyring())


def test_empty_and_oversized_secrets_refused(memory_store):
    with pytest.raises(CredentialError):
        memory_store.set_secret("x", "")
    with pytest.raises(CredentialError):
        memory_store.set_secret("x", "a" * 5000)


def test_stored_secret_is_redacted_from_logs(memory_store, redactor):
    memory_store.set_secret("n", "hunter2-password")
    assert "hunter2-password" not in redactor.redact("login with hunter2-password failed")


def test_dpapi_store_with_injected_cipher(tmp_path, redactor):
    # Stand-in cipher so the file logic runs everywhere; real DPAPI is tested on Windows below.
    store = DpapiCredentialStore(tmp_path, redactor=redactor,
                                 protect=lambda d, e: bytes(b ^ 0x5A for b in d),
                                 unprotect=lambda d, e: bytes(b ^ 0x5A for b in d))
    store.set_secret("apple-id-password:a@b.com", "pässwörd")
    files = list(tmp_path.iterdir())
    assert len(files) == 1 and b"p\xc3\xa4ssw" not in files[0].read_bytes()
    assert "a@b.com" not in files[0].name
    assert store.get_secret("apple-id-password:a@b.com") == "pässwörd"
    assert store.delete_secret("apple-id-password:a@b.com")
    assert store.get_secret("apple-id-password:a@b.com") is None


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI exists only on Windows")
def test_real_dpapi_round_trip():
    blob = dpapi.protect(b"secret", b"entropy")
    assert blob != b"secret"
    assert dpapi.unprotect(blob, b"entropy") == b"secret"
    with pytest.raises(dpapi.DpapiError):
        dpapi.unprotect(blob, b"wrong-entropy")


@pytest.mark.skipif(sys.platform != "win32", reason="Credential Manager exists only on Windows")
def test_real_windows_credential_manager():
    store = KeyringCredentialStore()
    name = "apple-id-password:photovault-test@example.invalid"
    try:
        store.set_secret(name, "pv-test-secret")
        assert store.get_secret(name) == "pv-test-secret"
    finally:
        store.delete_secret(name)


def test_dpapi_unavailable_off_windows(tmp_path):
    if sys.platform == "win32":
        pytest.skip("Windows has DPAPI")
    with pytest.raises(CredentialError):
        DpapiCredentialStore(tmp_path)


def test_account_service_never_puts_password_in_db(db, memory_store):
    svc = AccountService(AccountRepository(db), memory_store)
    svc.save_password("Me@Example.com", "TopSecret!123")
    assert svc.get_password("me@example.com") == "TopSecret!123"
    dump = "\n".join(db.conn.iterdump())
    assert "TopSecret!123" not in dump
    row = AccountRepository(db).get_by_identifier("me@example.com")
    assert row["authentication_reference"] == apple_id_reference("me@example.com")
    assert row["authentication_reference"].startswith(ICLOUDPD_KEYRING_SERVICE)
    assert svc.forget_password("me@example.com")
    assert not svc.has_password("me@example.com")


def test_account_service_without_store(db):
    svc = AccountService(AccountRepository(db), None)
    with pytest.raises(CredentialError):
        svc.save_password("a@b.com", "x" * 8)
    assert svc.has_password("a@b.com") is False


def test_icloudpd_service_name_matches_icloudpd_source():
    # pyicloud_ipd/utils.py in icloudpd 1.36.2: KEYRING_SYSTEM = "pyicloud://icloud-password"
    backend = FakeSecureKeyring()
    store = KeyringCredentialStore(backend, service=ICLOUDPD_KEYRING_SERVICE)
    store.set_secret("me@example.com", "pw-123456")
    assert backend.data[("pyicloud://icloud-password", "me@example.com")] == "pw-123456"
