import json
import subprocess
import sys
from pathlib import Path

from app.main import main
from app.paths import AppPaths
from app.services.app_context import bootstrap

ROOT = Path(__file__).resolve().parents[1]


def test_bootstrap_creates_everything(tmp_path, memory_store):
    paths = AppPaths(tmp_path / "pv")
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    try:
        for d in paths.all_dirs():
            assert d.is_dir()
        assert paths.database_file.exists()
        assert ctx.db.integrity_ok()
        assert ctx.settings.sync_interval_minutes == 30
    finally:
        ctx.close()


def test_bootstrap_recovers_after_crash(tmp_path, memory_store):
    from app.database.repositories import DiscoveredAsset
    paths = AppPaths(tmp_path / "pv")
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    acc = ctx.accounts.upsert("a@b.com")
    ctx.media.upsert_discovered(acc, DiscoveredAsset("X", "IMG.HEIC", "photo", 10))
    ctx.db.execute("UPDATE media SET download_status='downloading'")
    job = ctx.sync.create_job("incremental", acc)
    ctx.sync.set_status(job, "running")
    ctx.db.conn.close()  # simulate a crash: no clean shutdown

    ctx2 = bootstrap(paths, credentials=memory_store, console_logging=False)
    try:
        assert ctx2.recovered == {"media_requeued": 1, "jobs_abandoned": 1}
        assert ctx2.media.counts_by_status() == {"pending": 1}
    finally:
        ctx2.close()


def test_cli_status_and_settings(tmp_path, capsys):
    data = tmp_path / "pv"
    backup = tmp_path / "backup"
    backup.mkdir()
    assert main(["--data-dir", str(data), "--set-backup-folder", str(backup),
                 "--set-apple-id", "me@example.com"]) == 0
    capsys.readouterr()
    assert main(["--data-dir", str(data), "--status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["apple_id"] == "me@example.com"
    assert status["backup_folder"] == str(backup)
    assert status["database_ok"] is True
    assert "password" not in json.dumps(status).replace("password_saved", "")


def test_cli_rejects_invalid_setting(tmp_path, capsys):
    assert main(["--data-dir", str(tmp_path / "pv"), "--set-backup-folder", "relative"]) == 2


def test_cli_runs_as_module(tmp_path):
    result = subprocess.run([sys.executable, "-m", "app.main", "--data-dir", str(tmp_path / "pv"),
                             "--init"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "data folder ready" in result.stdout


def _two_accounts(tmp_path, memory_store):
    from app.services.account_service import AccountService
    paths = AppPaths(tmp_path / "pv")
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    try:
        svc = AccountService(ctx.accounts, memory_store, ctx=ctx)
        a = svc.add_account("a@x.com", "Dad", str(tmp_path / "bk_a"))
        b = svc.add_account("b@y.com", "Sara", str(tmp_path / "bk_b"))
    finally:
        ctx.close()
    return paths, a, b


def test_cli_requires_account_when_several(tmp_path, memory_store, capsys):
    paths, _, _ = _two_accounts(tmp_path, memory_store)
    data = ["--data-dir", str(paths.root)]
    for action in (["--sync", "incremental"], ["--sign-in"], ["--forget-password"],
                   ["--set-backup-folder", str(tmp_path / "new")]):
        assert main(data + action) == 2
        err = capsys.readouterr().err
        assert "Several accounts: use --account with one of: a@x.com, b@y.com" in err
    assert main(data + ["--account", "nobody@z", "--sign-in"]) == 2
    err = capsys.readouterr().err
    assert "a@x.com" in err and "b@y.com" in err


def test_cli_account_option_is_case_insensitive_and_checks_folder(tmp_path, memory_store, capsys):
    paths, a, _ = _two_accounts(tmp_path, memory_store)
    data = ["--data-dir", str(paths.root)]
    # Nested in the other account's folder: refused.
    assert main(data + ["--account", "A@X.COM", "--set-backup-folder",
                        str(tmp_path / "bk_b" / "inner")]) == 2
    assert "Sara" in capsys.readouterr().err
    assert main(data + ["--account", "A@X.COM", "--set-backup-folder", str(tmp_path / "moved")]) == 0
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    try:
        assert ctx.accounts.get(a)["backup_folder"] == str(tmp_path / "moved")
    finally:
        ctx.close()


def test_cli_status_lists_accounts(tmp_path, memory_store, capsys):
    paths, _, _ = _two_accounts(tmp_path, memory_store)
    assert main(["--data-dir", str(paths.root), "--status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert [a["apple_id"] for a in status["accounts"]] == ["a@x.com", "b@y.com"]
    first = status["accounts"][0]
    assert first["name"] == "Dad"
    assert first["backup_folder"] == str(tmp_path / "bk_a")
    assert first["last_backup"] is None
    assert set(first) == {"apple_id", "name", "backup_folder", "backup_folder_state",
                          "auth_status", "password_saved", "last_backup", "backup_state"}
    assert status["apple_id"] == "a@x.com"
    assert status["backup_folder"] == str(tmp_path / "bk_a")


def _one_account(tmp_path, memory_store):
    paths = AppPaths(tmp_path / "pv")
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    try:
        ctx.settings_service.update(apple_id="dad@x.com", backup_folder=str(tmp_path / "bk"))
    finally:
        ctx.close()
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)   # adopts Dad
    try:
        assert len(ctx.accounts.configured()) == 1
    finally:
        ctx.close()
    return paths


def _global_and_rows(paths, memory_store):
    ctx = bootstrap(paths, credentials=memory_store, console_logging=False)
    try:
        s = ctx.settings_service.load()
        return (s.apple_id, s.backup_folder), [(r["account_identifier"], r["backup_folder"])
                                               for r in ctx.accounts.list()]
    finally:
        ctx.close()


def test_cli_set_apple_id_refused_once_an_account_is_set_up(tmp_path, memory_store, capsys):
    paths = _one_account(tmp_path, memory_store)
    before = _global_and_rows(paths, memory_store)
    assert main(["--data-dir", str(paths.root), "--set-apple-id", "sara@y.com"]) == 2
    assert "accounts" in capsys.readouterr().err.lower()
    assert _global_and_rows(paths, memory_store) == before
    # Naming the account already set up changes nothing, so it is allowed.
    assert main(["--data-dir", str(paths.root), "--set-apple-id", "dad@x.com"]) == 0
    assert _global_and_rows(paths, memory_store) == before


def test_cli_import_settings_refused_if_it_changes_the_account(tmp_path, memory_store, capsys):
    paths = _one_account(tmp_path, memory_store)
    before = _global_and_rows(paths, memory_store)
    for data in ({"apple_id": "sara@y.com"}, {"backup_folder": str(tmp_path / "other")}):
        f = tmp_path / "import.json"
        f.write_text(json.dumps({**data, "sync_interval_minutes": 45}), encoding="utf-8")
        assert main(["--data-dir", str(paths.root), "--import-settings", str(f)]) == 2
        assert "--account" in capsys.readouterr().err
        assert _global_and_rows(paths, memory_store) == before
    f.write_text(json.dumps({"sync_interval_minutes": 45}), encoding="utf-8")
    assert main(["--data-dir", str(paths.root), "--import-settings", str(f)]) == 0
