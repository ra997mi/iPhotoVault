"""PhotoVault entry point.

    PhotoVault.exe                        open the desktop window (starts the worker if needed)
    PhotoVault.exe --worker               background worker with tray icon (Task Scheduler uses this)
    PhotoVault.exe --worker --headless    background worker without tray icon

Command line tools (useful for testing and troubleshooting):
    --status                      print status as JSON (no secrets)
    --account APPLE_ID            which account --sync, --sign-in, --set-backup-folder,
                                  --save-password and --forget-password act on (needed
                                  when several accounts are set up)
    --set-apple-id ID / --set-backup-folder PATH
    --save-password / --forget-password
    --sign-in                     sign in to iCloud in this console (asks for the code)
    --sync {incremental,full_scan,retry_failed,rescan,verify,albums}
                                  run one backup in the foreground
    --register-startup / --unregister-startup
    --export-settings FILE / --import-settings FILE
    --data-dir DIR                use a separate data folder (testing)
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import threading
from pathlib import Path

from app import DISPLAY_NAME, __version__
from app.config import SettingsError
from app.paths import AppPaths
from app.security.credentials import CredentialError
from app.services.account_service import AccountService
from app.services.app_context import AppContext, bootstrap
from app.services.health import backup_health, overdue, with_overdue
from app.storage.disk import check_destination

ACTIONS = ("init", "status", "set_backup_folder", "set_apple_id", "save_password",
           "forget_password", "export_settings", "import_settings", "sign_in", "sync",
           "register_startup", "unregister_startup", "refresh_startup",
           "stop_worker", "remove_app_data")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="photovault", description=f"{DISPLAY_NAME} {__version__}")
    p.add_argument("--version", action="version", version=f"{DISPLAY_NAME} {__version__}")
    p.add_argument("--data-dir", type=Path, help="override the iPhotoVault data folder")
    p.add_argument("--gui", action="store_true", help="open the desktop window")
    p.add_argument("--worker", action="store_true", help="run the background worker")
    p.add_argument("--headless", action="store_true", help="worker without tray icon")
    p.add_argument("--init", action="store_true", help="create folders and database")
    p.add_argument("--status", action="store_true", help="print status as JSON")
    p.add_argument("--account", metavar="APPLE_ID",
                   help="the account for --sync, --sign-in, --set-backup-folder, "
                        "--save-password and --forget-password")
    p.add_argument("--set-backup-folder", metavar="PATH")
    p.add_argument("--set-apple-id", metavar="APPLE_ID")
    p.add_argument("--save-password", action="store_true",
                   help="store the Apple ID password in Windows Credential Manager")
    p.add_argument("--forget-password", action="store_true")
    p.add_argument("--sign-in", action="store_true", help="sign in to iCloud in this console")
    p.add_argument("--sync", choices=["incremental", "full_scan", "retry_failed", "rescan",
                                      "verify", "albums"])
    p.add_argument("--register-startup", action="store_true")
    p.add_argument("--unregister-startup", action="store_true")
    p.add_argument("--refresh-startup", action="store_true",
                   help="used after an update: renew the startup task if there is one")
    p.add_argument("--stop-worker", action="store_true", help="ask the background worker to exit")
    p.add_argument("--remove-app-data", action="store_true",
                   help="used by the uninstaller: forget all accounts and saved passwords and "
                        "delete iPhotoVault's own data (never the backup folders)")
    p.add_argument("--export-settings", metavar="FILE", type=Path)
    p.add_argument("--import-settings", metavar="FILE", type=Path)
    return p


class AccountChoiceError(Exception):
    """--account is missing or unknown; the message says what to use."""


def resolve_account(ctx: AppContext, apple_id: str | None) -> AppContext:
    """The context to act on: scoped to one configured account, or `ctx` itself when no
    account is set up yet (first-run sign-in still works on the global settings)."""
    rows = ctx.accounts.configured()
    if not rows:
        if apple_id:
            raise AccountChoiceError(f"No account is set up yet, so --account {apple_id} "
                                     "cannot match. Use --set-apple-id first.")
        return ctx
    names = ", ".join(r["account_identifier"] for r in rows)
    if apple_id:
        wanted = apple_id.strip().lower()
        for row in rows:
            if row["account_identifier"].lower() == wanted:
                return ctx.for_account(row["id"])
        raise AccountChoiceError(f"Unknown account {apple_id}. Configured accounts: {names}")
    if len(rows) > 1:
        raise AccountChoiceError(f"Several accounts: use --account with one of: {names}")
    return ctx.for_account(rows[0]["id"])


def _global_account_change(ctx: AppContext, args) -> str | None:
    """Why --set-apple-id / --import-settings must not run, or None.

    Once an account is set up, the global Apple ID and backup folder only describe the
    first account before it was adopted; changing them would make the next start adopt
    another Apple ID with the first account's backup folder."""
    if not ctx.accounts.configured():
        return None                                  # first run: set up the first account
    current = ctx.settings_service.load()
    wanted: dict = {}
    if args.set_apple_id:
        wanted["apple_id"] = args.set_apple_id
    if args.import_settings:
        try:
            data = json.loads(Path(args.import_settings).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None                              # the import itself reports the problem
        if isinstance(data, dict):
            wanted.update({k: data[k] for k in ("apple_id", "backup_folder") if k in data})
    changed = []
    # Exact match only: the account row is keyed by the Apple ID as it was typed.
    if "apple_id" in wanted and str(wanted["apple_id"] or "").strip() != current.apple_id.strip():
        changed.append("Apple ID")
    if "backup_folder" in wanted and str(wanted["backup_folder"] or "").strip() != \
            current.backup_folder.strip():
        changed.append("backup folder")
    if not changed:
        return None
    return (f"Refused: this would change the {' and '.join(changed)} while accounts are set "
            "up. Add or edit accounts in the iPhotoVault window, or use --account with "
            "--set-backup-folder, --sign-in and the other per-account options.")


def _account_entry(ctx: AppContext, row, accounts: AccountService) -> dict:
    scoped = ctx.for_account(row["id"])
    s = scoped.settings
    dest = check_destination(s.backup_folder, warn_percent=s.storage_warning_percent,
                             warn_min_bytes=s.storage_warning_min_gb * 1024 ** 3)
    last = scoped.sync.last_successful()
    return {"apple_id": row["account_identifier"],
            "name": row["display_name"] or row["account_identifier"],
            "backup_folder": s.backup_folder or None,
            "backup_folder_state": dest.state.value,
            "auth_status": row["auth_status"],
            "password_saved": accounts.has_password(row["account_identifier"]),
            "last_backup": last["completed_at"] if last else None,
            "backup_state": with_overdue(backup_health(scoped.media, scoped.sync),
                                         overdue(scoped.sync.waiting_since())).text}


def status(ctx: AppContext) -> dict:
    from app.workers.ipc import WorkerClient
    accounts = AccountService(ctx.accounts, ctx.apple_password_store)
    rows = ctx.accounts.configured()
    entries = [_account_entry(ctx, r, accounts) for r in rows]
    # The top-level keys describe the first account (or the global settings before any).
    first = ctx.for_account(rows[0]["id"]) if rows else ctx
    s = first.settings
    dest = check_destination(s.backup_folder, warn_percent=s.storage_warning_percent,
                             warn_min_bytes=s.storage_warning_min_gb * 1024 ** 3)
    last = first.sync.last_successful()
    account = ctx.accounts.get_by_identifier(s.apple_id.lower()) if s.apple_id else None
    worker = WorkerClient(ctx.db)
    from app.icloud.locator import IcloudpdNotFound, locate
    try:
        info = locate()
        engine = f"icloudpd {info.version_text}" + ("" if info.supported else " (untested version)")
    except IcloudpdNotFound:
        engine = "missing"
    return {
        "version": __version__,
        "engine": engine,
        "data_folder": str(ctx.paths.root),
        "database_ok": ctx.db.integrity_ok(),
        "credential_store": ctx.apple_password_store.backend_name if ctx.apple_password_store else None,
        "credential_store_error": ctx.credential_error,
        "apple_id": s.apple_id or None,
        "auth_status": account["auth_status"] if account else "signed_out",
        "password_saved": bool(s.apple_id) and accounts.has_password(s.apple_id),
        "backup_folder": s.backup_folder or None,
        "backup_folder_state": dest.state.value,
        "backup_folder_message": dest.message,
        "free_bytes": dest.free_bytes,
        "accounts": entries,
        "media_by_status": first.media.counts_by_status(),
        "media_by_type": first.media.counts_by_type(),
        "bytes_backed_up": first.media.total_bytes_stored(),
        "last_successful_sync": last["completed_at"] if last else None,
        "worker_running": worker.is_alive(),
        "worker_status": worker.state().get("status"),
        "recovered_on_start": ctx.recovered,
    }


def console_sign_in(ctx: AppContext) -> int:
    from app.icloud.auth import AuthService, AuthState

    s = ctx.settings
    if not s.apple_id:
        print("Set your Apple ID first with --set-apple-id.", file=sys.stderr)
        return 2
    waiting = threading.Event()
    done_states = {AuthState.SIGNED_IN, AuthState.FAILED, AuthState.NEEDS_PASSWORD,
                   AuthState.SIGNED_OUT}

    def on_change(st) -> None:
        print(f"[{st.state.value}] {st.message}")
        if st.state == AuthState.NEEDS_CODE or st.state in done_states:
            waiting.set()

    # A new connection per call: the auth callbacks run on another thread.
    def db_status(apple_id: str, value: str) -> None:
        c = ctx.clone_for_thread()
        try:
            row = c.accounts.get_by_identifier(apple_id)
            acc_id = row["id"] if row else c.accounts.upsert(apple_id)
            c.accounts.set_auth_status(acc_id, value)
        finally:
            c.close()

    auth = AuthService(session_dir=ctx.session_dir, settings_provider=lambda: s,
                       password_store=ctx.apple_password_store, on_change=on_change,
                       on_db_status=db_status)
    password = getpass.getpass(f"Apple ID password for {s.apple_id} (Enter = use saved): ") or None
    auth.sign_in(s.apple_id, password, remember=s.store_apple_id_password)
    while True:
        waiting.wait()
        waiting.clear()
        st = auth.status
        if st.state in done_states:
            break
        if st.state == AuthState.NEEDS_CODE:
            for key, label in st.sms_options:
                print(f"  type '{key}' to get a text message at {label}")
            answer = input("Verification code: ").strip()
            if answer in {k for k, _ in st.sms_options}:
                auth.request_sms(answer)
            else:
                try:
                    auth.submit_code(answer)
                except ValueError as exc:
                    print(exc)
                    waiting.set()
    auth.wait()
    if auth.status.state == AuthState.SIGNED_IN:
        from app.workers.ipc import WorkerClient
        WorkerClient(ctx.db).send("auth_changed")
        return 0
    return 1


def run_sync(ctx: AppContext, mode_name: str) -> int:
    from app.services.sync_engine import SyncEngine, SyncMode

    def show(p) -> None:
        line = f"\r{p.phase:<11} downloaded {p.downloaded}"
        if p.expected:
            line += f" (library {p.expected})"
        line += f"  failed {p.failed}  {p.speed_bps / 1e6:5.1f} MB/s  {p.current[:40]:<40}"
        print(line, end="", flush=True)

    res = SyncEngine(ctx, on_progress=show).run(SyncMode(mode_name))
    print()
    print(json.dumps({"outcome": res.outcome.value, "message": res.message,
                      "downloaded": res.files_downloaded, "failed": res.files_failed,
                      "new_media": res.new_media}, indent=2))
    return 0 if res.outcome.value in ("success", "partial") else 1


def main(argv: list[str] | None = None) -> int:
    if sys.stdout is None or sys.stderr is None:  # windowed .exe has no console
        import os
        devnull = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or devnull
        sys.stderr = sys.stderr or devnull
    args = build_parser().parse_args(argv)
    paths = AppPaths(args.data_dir) if args.data_dir else AppPaths.default()
    no_action = not any(getattr(args, k) for k in ACTIONS)

    if args.worker:
        ctx = bootstrap(paths, console_logging=args.headless, log_file="worker.log")
        try:
            if args.headless:
                from app.workers.worker import AlreadyRunning, WorkerService
                try:
                    return WorkerService(ctx).run_forever()
                except AlreadyRunning as exc:
                    print(exc)
                    return 0
            from app.workers.tray_app import run_tray
            return run_tray(ctx)
        finally:
            ctx.close()

    if args.gui or (no_action and getattr(sys, "frozen", False)):
        from app.gui.app import run_gui
        return run_gui(paths)

    if args.remove_app_data:
        if not paths.root.exists():
            return 0
        from app.services.maintenance import remove_app_data
        removed = remove_app_data(bootstrap(paths, console_logging=False))   # closes it
        print("Removed: " + (", ".join(removed) or "nothing"))
        return 0

    if (args.stop_worker or args.unregister_startup) and not paths.database_file.exists():
        # The uninstaller's last steps, after it removed the data: opening the database here
        # would create the whole data folder again. Without one, no worker is running either.
        chosen = {k for k in ACTIONS if getattr(args, k)}
        if chosen <= {"stop_worker", "unregister_startup"}:
            if args.unregister_startup:
                from app.scheduler import windows_task
                ok, msg = windows_task.apply_setting(False)
                print(msg)
                return 0 if ok else 1
            return 0

    ctx = bootstrap(paths, console_logging=False)
    try:
        accounts = AccountService(ctx.accounts, ctx.apple_password_store)
        problem = _global_account_change(ctx, args)
        if problem:
            print(problem, file=sys.stderr)
            return 2
        if args.set_backup_folder:
            target = resolve_account(ctx, args.account)
            if target.account_id is not None:
                problem = accounts.check_new_folder(args.set_backup_folder,
                                                    exclude_account=target.account_id)
                if problem:
                    print(f"Invalid setting - {problem}", file=sys.stderr)
                    return 2
                from app.services.relocation import use_folder
                use_folder(target, args.set_backup_folder, target.account_id)
            else:
                target.settings_service.update(backup_folder=args.set_backup_folder)
        if args.set_apple_id:
            ctx.settings_service.update(apple_id=args.set_apple_id.strip())
            accounts.register_account(args.set_apple_id)
        if args.save_password:
            target = resolve_account(ctx, args.account)
            apple_id = target.settings.apple_id
            if not apple_id:
                print("Set your Apple ID first with --set-apple-id.", file=sys.stderr)
                return 2
            pw = getpass.getpass(f"Apple ID password for {apple_id}: ")
            accounts.save_password(apple_id, pw)
            print(f"Password saved in {ctx.apple_password_store.backend_name}.")
        if args.forget_password:
            target = resolve_account(ctx, args.account)
            if target.settings.apple_id:
                accounts.forget_password(target.settings.apple_id)
                print("Saved password removed.")
        if args.export_settings:
            from app.config import ACCOUNT_FIELDS
            omit = ACCOUNT_FIELDS if ctx.accounts.configured() else ()   # those live on accounts
            ctx.settings_service.export_json(args.export_settings, omit=omit)
        if args.import_settings:
            ctx.settings_service.import_json(args.import_settings)
        if args.register_startup or args.unregister_startup:
            from app.scheduler import windows_task
            ok, msg = windows_task.apply_setting(bool(args.register_startup))
            print(msg)
            if ok or args.unregister_startup:      # Settings shows what Setup was told
                ctx.settings_service.update(start_with_windows=bool(args.register_startup))
            if not ok:
                return 1
        if args.refresh_startup:
            from app.scheduler import windows_task
            ok, msg = windows_task.refresh()
            print(msg)
            if not ok:
                return 1
        if args.stop_worker:
            from app.workers.ipc import WorkerClient
            client = WorkerClient(ctx.db)
            if client.is_alive():
                client.send("shutdown")
                print("Background worker asked to stop.")
        if args.sign_in:
            return console_sign_in(resolve_account(ctx, args.account))
        if args.sync:
            return run_sync(resolve_account(ctx, args.account), args.sync)
        if args.init:
            print(f"{DISPLAY_NAME} data folder ready: {ctx.paths.root}")
        if args.status or no_action:
            print(json.dumps(status(ctx), indent=2))
        return 0
    except AccountChoiceError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except SettingsError as exc:
        print(f"Invalid setting - {exc}", file=sys.stderr)
        return 2
    except CredentialError as exc:
        print(f"Credential storage problem - {exc}", file=sys.stderr)
        return 3
    finally:
        ctx.close()


if __name__ == "__main__":
    sys.exit(main())
