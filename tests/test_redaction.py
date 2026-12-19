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
