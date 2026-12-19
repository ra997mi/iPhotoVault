import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

from app.database.connection import Database
from app.database.migrations import apply_migrations
from app.database.repositories import AccountRepository, MediaRepository, SyncRepository
from app.paths import AppPaths
from app.security.credentials import MemoryCredentialStore
from app.security.redaction import SecretRedactor


@pytest.fixture
def paths(tmp_path):
    return AppPaths(tmp_path / "data").ensure()


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    apply_migrations(database)
    yield database
    database.close()


@pytest.fixture
def account_id(db):
    return AccountRepository(db).upsert("someone@example.com")


@pytest.fixture
def media(db):
    return MediaRepository(db)


@pytest.fixture
def sync(db):
    return SyncRepository(db)


@pytest.fixture
def redactor():
    return SecretRedactor()


@pytest.fixture
def memory_store(redactor):
    return MemoryCredentialStore(redactor)


# ---------------------------------------------------------------- simulated icloudpd
import json
import sys
from pathlib import Path

from app.icloud.locator import IcloudpdInfo

FAKE = str(Path(__file__).with_name("fake_icloudpd.py"))


class FakeCloud:
    def __init__(self, path: Path, monkeypatch) -> None:
        self.path = path
        self.calls_log = path.with_suffix(".calls")
        self.state = {"session_valid": True, "auth": "ok", "code": "123456", "assets": [],
                      "log": str(self.calls_log)}
        self.save()
        monkeypatch.setenv("FAKE_ICLOUDPD_STATE", str(path))
        monkeypatch.setenv("PHOTOVAULT_ICLOUDPD", FAKE)
        self.engine = IcloudpdInfo((sys.executable, FAKE), (1, 36, 2))

    def save(self) -> None:
        self.path.write_text(json.dumps(self.state), encoding="utf-8")

    def load(self) -> dict:
        self.state = json.loads(self.path.read_text(encoding="utf-8"))
        return self.state

    def set(self, **kw) -> "FakeCloud":
        self.load()
        self.state.update(kw)
        self.save()
        return self

    def add(self, name, date="2025-06-01T10:00:00", type="photo", size=1000, **kw) -> None:
        self.load()
        self.state["assets"].append({"name": name, "date": date, "type": type, "size": size, **kw})
        self.save()

    def calls(self) -> list[list[str]]:
        if not self.calls_log.exists():
            return []
        return [json.loads(l) for l in self.calls_log.read_text().splitlines()]


@pytest.fixture
def fake_cloud(tmp_path, monkeypatch):
    return FakeCloud(tmp_path / "fake_state.json", monkeypatch)
