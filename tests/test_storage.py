import hashlib
import os

import pytest

from app.security.path_safety import is_absolute_any
from app.storage.atomic import atomic_move, atomic_write, cleanup_stale_temp_files, TEMP_SUFFIX
from app.storage.disk import DestinationState, check_destination
from app.storage.hashing import is_sha256_hex, sha256_file


# ---------------------------------------------------------------- filenames / paths
def test_absolute_path_detection():
    assert is_absolute_any("D:\\PhotoVault")
    assert is_absolute_any("\\\\nas\\share")
    assert not is_absolute_any("PhotoVault")
    assert not is_absolute_any("D:PhotoVault")


# ---------------------------------------------------------------- hashing
def test_sha256_file_matches_hashlib(tmp_path):
    data = os.urandom(3 * 1024 * 1024 + 7)
    f = tmp_path / "f.bin"
    f.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    assert sha256_file(f) == digest
    assert is_sha256_hex(digest) and not is_sha256_hex("ABC")


def test_corruption_detected(tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"original content")
    digest = sha256_file(f)
    f.write_bytes(b"originaL content")
    assert sha256_file(f) != digest


def test_hash_cancellation(tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"x" * 10)
    with pytest.raises(InterruptedError):
        sha256_file(f, should_cancel=lambda: True)


# ---------------------------------------------------------------- atomic writes
def test_atomic_write_success(tmp_path):
    dest = tmp_path / "sub" / "a.jpg"
    with atomic_write(dest) as fh:
        fh.write(b"data")
    assert dest.read_bytes() == b"data"
    assert not list(tmp_path.rglob(f"*{TEMP_SUFFIX}"))


def test_atomic_write_interrupted_leaves_nothing(tmp_path):
    dest = tmp_path / "a.jpg"
    with pytest.raises(ConnectionError):
        with atomic_write(dest) as fh:
            fh.write(b"partial")
            raise ConnectionError("network dropped")
    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []


def test_atomic_write_never_overwrites_existing(tmp_path):
    dest = tmp_path / "a.jpg"
    dest.write_bytes(b"verified original, larger")
    with pytest.raises(FileExistsError):
        with atomic_write(dest) as fh:
            fh.write(b"small")
    assert dest.read_bytes() == b"verified original, larger"


def test_atomic_move_no_overwrite(tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(b"new")
    dest = tmp_path / "dest.bin"
    dest.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        atomic_move(src, dest)
    assert dest.read_bytes() == b"old" and src.exists()


def test_atomic_move(tmp_path):
    src = tmp_path / "a" / "src.bin"
    src.parent.mkdir()
    src.write_bytes(b"x")
    dest = atomic_move(src, tmp_path / "b" / "c" / "dest.bin")
    assert dest.read_bytes() == b"x" and not src.exists()


def test_cleanup_stale_temp_files(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / f".x.jpg.abc{TEMP_SUFFIX}").write_bytes(b"")
    (tmp_path / "d" / "keep.jpg").write_bytes(b"")
    assert cleanup_stale_temp_files(tmp_path) == 1
    assert (tmp_path / "d" / "keep.jpg").exists()


# ---------------------------------------------------------------- destination checks
def test_destination_states(tmp_path):
    assert check_destination("").state is DestinationState.NOT_CONFIGURED
    assert check_destination(str(tmp_path / "nope")).state is DestinationState.MISSING
    assert check_destination(str(tmp_path / "new"), create=True, warn_min_bytes=0,
                             warn_percent=1).usable
    f = tmp_path / "file"
    f.write_bytes(b"")
    assert check_destination(str(f)).state is DestinationState.NOT_A_DIRECTORY


def test_low_space_warning(tmp_path):
    status = check_destination(str(tmp_path), warn_min_bytes=10 ** 18)
    assert status.state is DestinationState.LOW_SPACE and status.usable


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="permission bits not enforced")
def test_not_writable(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        assert check_destination(str(ro)).state is DestinationState.NOT_WRITABLE
    finally:
        ro.chmod(0o700)
