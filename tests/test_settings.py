import json
from dataclasses import replace

import pytest

from app.config import Settings, SettingsError, SettingsService
from app.database.repositories import SettingsRepository


@pytest.fixture
def svc(db):
    return SettingsService(SettingsRepository(db))


def test_defaults_match_spec():
    s = Settings()
    assert s.sync_interval_minutes == 30
    assert s.folder_structure == "{:%Y/%Y-%m}"
    assert s.include_hidden_in_backups is True   # user decision 2026-12-19
    assert s.validation_errors() == {}


def test_every_folder_layout_works_with_icloudpd_formatting():
    from datetime import datetime
    from app.config import FOLDER_STRUCTURES
    for layout in FOLDER_STRUCTURES:
        if layout != "none":
            layout.format(datetime(2025, 6, 1))   # exactly how icloudpd applies it


def test_settings_contain_no_secret_fields():
    names = set(Settings().to_dict())
    assert not {n for n in names if "password" in n and n != "store_apple_id_password"}


def test_round_trip(svc):
    svc.update(apple_id="me@example.com", backup_folder="D:\\PhotoVault", sync_interval_minutes=60)
    loaded = svc.load()
    assert loaded.apple_id == "me@example.com"
    assert loaded.backup_folder == "D:\\PhotoVault"
    assert loaded.sync_interval_minutes == 60


@pytest.mark.parametrize("field,value", [
    ("sync_interval_minutes", 1),
    ("theme", "purple"), ("file_naming", "date_prefix"), ("apple_id", "not an id"), ("backup_folder", "relative\\path"),
    ("backup_folder", "D:\\bad|name"), ("folder_structure", "../../etc"),
    ("auto_sync", "yes"), ("sync_interval_minutes", True),
])
def test_invalid_values_rejected(svc, field, value):
    with pytest.raises(SettingsError) as exc:
        svc.update(**{field: value})
    assert field in exc.value.errors


def test_accepts_unc_and_phone_apple_id():
    s = replace(Settings(), backup_folder="\\\\nas\\photos\\PhotoVault", apple_id="+44 7700 900123")
    assert s.validation_errors() == {}


def test_corrupt_stored_value_falls_back_to_default(svc, db):
    SettingsRepository(db).set_many({"sync_interval_minutes": -5, "theme": "dark",
                                     "obsolete_key": 1})
    s = svc.load()
    assert s.sync_interval_minutes == 30
    assert s.theme == "dark"


def test_export_import(svc, tmp_path):
    svc.update(theme="dark")
    f = tmp_path / "settings.json"
    svc.export_json(f)
    data = json.loads(f.read_text())
    data["theme"] = "light"
    f.write_text(json.dumps(data))
    assert svc.import_json(f).theme == "light"


def test_import_rejects_unknown_keys(svc, tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"delete_from_icloud": True}))
    with pytest.raises(SettingsError):
        svc.import_json(f)


def test_retired_settings_in_old_files_are_ignored_quietly(caplog):
    """'concurrent_downloads' was removed (icloudpd downloads one file at a time)."""
    s = Settings.from_dict({"concurrent_downloads": 3}, strict=True)
    assert not hasattr(s, "concurrent_downloads")
    assert "unknown" not in caplog.text.lower()
