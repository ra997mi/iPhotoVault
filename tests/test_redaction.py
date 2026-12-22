import logging

import pytest

from app.logging_setup import configure_logging
from app.security.redaction import SecretRedactor, mask_email


@pytest.mark.parametrize("text,secret", [
    ("password=hunter22", "hunter22"),
    ('{"password": "abc123xyz"}', "abc123xyz"),
    ("X-Apple-Session-Token: AQAAAABk7qq", "AQAAAABk7qq"),
    ("Cookie=X-APPLE-WEBAUTH-TOKEN-zzzz", "X-APPLE-WEBAUTH-TOKEN-zzzz"),
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc", "eyJhbGciOiJIUzI1NiJ9"),
    ("Enter verification code: 123456", "123456"),
    ("icloudpd -u a@b.com --password hunter22 -d D:\\x", "hunter22"),
    ("trust_token=abcdefgh", "abcdefgh"),
])
def test_patterns_are_redacted(text, secret):
    assert secret not in SecretRedactor().redact(text)


def test_registered_secret_redacted_anywhere():
    r = SecretRedactor()
    r.register("correct horse battery")
    assert "correct horse" not in r.redact("weird error: 'correct horse battery' rejected")


def test_short_secrets_not_registered():
    r = SecretRedactor()
    r.register("ab")
    assert r.redact("abc") == "abc"


def test_email_masking():
    assert mask_email("signed in as john.smith@icloud.com") == "signed in as j***@icloud.com"


def test_log_file_never_contains_secret(tmp_path):
    r = SecretRedactor()
    r.register("Sup3rS3cret!")
    configure_logging(tmp_path, "DEBUG", console=False, redactor=r)
    log = logging.getLogger("test")
    log.info("password=%s", "Sup3rS3cret!")
    log.debug("raw %s", "Sup3rS3cret!")
    try:
        raise ValueError("failed with Sup3rS3cret!")
    except ValueError:
        log.exception("boom")
    for h in logging.getLogger().handlers:
        h.flush()
    content = (tmp_path / "photovault.log").read_text(encoding="utf-8")
    assert "Sup3rS3cret!" not in content
    assert "boom" in content and "ValueError" in content


@pytest.mark.parametrize("text,expected", [
    ("HTTPSConnectionPool(host='cvws.icloud-content.com', port=443): Max retries exceeded with url: "
     "/B/AbC9xyz/IMG_1.HEIC?o=AoFg&v=1&e=1700000000&s=Sig-Nature (Caused by ReadTimeoutError)",
     "HTTPSConnectionPool(host='cvws.icloud-content.com', port=443): Max retries exceeded with url: "
     "/*** (Caused by ReadTimeoutError)"),
    ("404 Client Error for url: https://cvws.icloud-content.com/B/AbC9xyz?o=AoFg&s=Sig",
     "404 Client Error for url: https://cvws.icloud-content.com/***"),
    ("Cannot open 'https://p42.icloud.com:443?token2=Sig'.", "Cannot open 'https://p42.icloud.com:443/***'."),
    ("GET http://user:pw@host.example/a then https://b.example/c,d?s=Sig,Nature",
     "GET http://***/*** then https://b.example/***"),
])
def test_signed_links_are_hidden_and_the_server_stays(redactor, text, expected):
    assert redactor.redact(text) == expected


@pytest.mark.parametrize("text", [
    "Could not reach https://www.icloud.com", "See https://www.icloud.com/ first",
    "Photos/2025/IMG_1.HEIC downloaded", r"C:\Backup\Photos\IMG_1.HEIC is damaged"])
def test_other_text_with_slashes_is_kept(redactor, text):
    assert redactor.redact(text) == text
