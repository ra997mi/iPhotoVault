"""Signed checksum file: verification and the release signing script."""

import base64
from collections import namedtuple

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.updates.verify import VerifyError, check_setup, sha256_file, verify_sums
from scripts import sign_release
from scripts.make_update_key import main as make_key_main

Pair = namedtuple("Pair", "private public raw_private_b64")


def _pair() -> Pair:
    priv = Ed25519PrivateKey.generate()
    raw_pub = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    raw_priv = priv.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption())
    return Pair(priv, base64.b64encode(raw_pub).decode(), base64.b64encode(raw_priv).decode())


@pytest.fixture
def keypair():
    return _pair()


@pytest.fixture
def other_keypair():
    return _pair()


def sign(pair: Pair, data: bytes) -> str:
    return base64.b64encode(pair.private.sign(data)).decode()


def test_good_signature_gives_hashes(keypair):
    sums = b"a" * 64 + b"  iPhotoVault-Setup-1.1.0.exe\n"
    assert verify_sums(sums, sign(keypair, sums), [keypair.public]) == {
        "iPhotoVault-Setup-1.1.0.exe": "a" * 64}


def test_tampered_or_unknown_key_refused(keypair, other_keypair):
    sums = b"a" * 64 + b"  x.exe\n"
    with pytest.raises(VerifyError):
        verify_sums(sums + b" ", sign(keypair, sums), [keypair.public])
    with pytest.raises(VerifyError):
        verify_sums(sums, sign(other_keypair, sums), [keypair.public])
    with pytest.raises(VerifyError, match="no update key"):
        verify_sums(sums, sign(keypair, sums), [])


def test_second_key_also_accepted(keypair, other_keypair):
    sums = b"b" * 64 + b"  x.exe\n"
    assert verify_sums(sums, sign(other_keypair, sums),
                       [keypair.public, other_keypair.public]) == {"x.exe": "b" * 64}


@pytest.mark.parametrize("sig", ["not base64 !!!", "QUJD", ""])
def test_garbage_signature_is_verify_error(keypair, sig):
    with pytest.raises(VerifyError):
        verify_sums(b"a" * 64 + b"  x.exe\n", sig, [keypair.public])


def test_malformed_lines_refused(keypair):
    for bad in (b"abc  x.exe\n", b"A" * 64 + b"  x.exe\n", b"a" * 64 + b" x.exe\n",
                b"a" * 64 + b"  \n"):
        with pytest.raises(VerifyError):
            verify_sums(bad, sign(keypair, bad), [keypair.public])


def test_check_setup(tmp_path):
    f = tmp_path / "iPhotoVault-Setup-1.1.0.exe"
    f.write_bytes(b"setup")
    good = {f.name: sha256_file(f)}
    check_setup(f, good, f.name)
    with pytest.raises(VerifyError):
        check_setup(f, {f.name: "0" * 64}, f.name)
    with pytest.raises(VerifyError):
        check_setup(f, good, "iPhotoVault-Setup-1.2.0.exe")
    with pytest.raises(VerifyError):
        check_setup(f, {"other.exe": "0" * 64}, f.name)


def test_sign_release_script_round_trip(tmp_path, keypair, monkeypatch):
    monkeypatch.setenv("UPDATE_SIGNING_KEY", keypair.raw_private_b64)
    setup = tmp_path / "iPhotoVault-Setup-1.1.0.exe"
    zip_ = tmp_path / "iPhotoVault-1.1.0-portable.zip"
    setup.write_bytes(b"setup bytes")
    zip_.write_bytes(b"zip bytes")
    (tmp_path / "notes.txt").write_bytes(b"ignored")
    assert sign_release.main([str(tmp_path)]) == 0
    sums_bytes = (tmp_path / "SHA256SUMS.txt").read_bytes()
    sig = (tmp_path / "SHA256SUMS.txt.sig").read_text().strip()
    sums = verify_sums(sums_bytes, sig, [keypair.public])
    assert set(sums) == {setup.name, zip_.name}
    check_setup(setup, sums, setup.name)


def test_sign_release_without_key_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("UPDATE_SIGNING_KEY", raising=False)
    assert sign_release.main([str(tmp_path)]) == 1


def test_make_update_key_prints_usable_pair_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert make_key_main([]) == 0
    out = capsys.readouterr().out
    assert "UPDATE_SIGNING_KEY" in out and "keys.py" in out
    assert list(tmp_path.iterdir()) == []
    tokens = [t for t in out.split() if len(t) == 44 and t.endswith("=")]
    assert len(tokens) == 2
