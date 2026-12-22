# PhotoVault - notes for Claude Code

Windows 10/11 desktop app (shown as **iPhotoVault**) that backs up iCloud Photos (photos, videos, Live Photos, RAW, edits)
to local or external storage. Python 3.12+, PySide6, SQLite, icloudpd 1.36.2 as the download
engine, PyInstaller + Inno Setup for the installer.

## Status (1.2.0 on develop, not released; latest release 1.1.0, 2026-12-20)
- All 10 milestones from the original brief are implemented; about 840 tests (2 skip on Windows:
  Linux-only checks), about 2 minutes. Builds and passes all tests on Windows 11.
- Tested by the owner with a real Apple account (sign-in, 2FA, backups). Further real-account
  tests only with the owner's go-ahead.
  Manual checks still open: Task Scheduler, tray/notifications, installer.
- Git history was restarted at 1.0.0 (one commit, on main and develop). GitHub Actions:
  `tests` runs only by hand; a `v*` tag runs `build-windows` (tests, build, release).
  Windows only - no Linux CI.
- **Updater: released in 1.1.0.** `app/updates/` (worker side) and `app/gui/update_banner.py`.
  The public key is in `app/updates/keys.py`; the release build fails while it does not match
  the `UPDATE_SIGNING_KEY` secret. Not yet tested end to end (needs a release after 1.1.0).
- **1.2.0, not released** (2026-12-22): fixes from a full review and the reliability programme,
  see CHANGELOG.md. Built on the owner's PC; no real-account test yet. Put the release date in
  CHANGELOG.md before tagging.
- **Multiple iCloud accounts: done.** Each account has its own backup folder, session folder,
  password entry and schedule; CLI takes `--account APPLE_ID`; `--status` lists `accounts`.
- **iCloud viewer: done** (iCloud page; step 1 browse + badges, step 2 in-app video playback
  with QtMultimedia from PySide6-Addons). Look only. pyicloud_ipd is vendored from the v1.36.2
  tag; the viewer works on its own COPY of the session files (pyicloud rewrites them after
  every request); videos stream Apple's H.264 medium copy; signed links are secrets (memory
  only). Viewed files never go into the backup and are never counted as backed up.
- Apple answers HTTP 503 ("temporary refusing to serve icloudpd", `Ev.APPLE_REFUSING`) after
  too many sign-ins in a short time; every *Check connection* and every sign-in after a
  reset counts. `AuthService` never runs a check beside a sign-in or another check.
- A library can keep everything in the **Hidden** album (whole-library listing = 0).
  Backups therefore also run `icloudpd --album Hidden` into `<backup>\Hidden\` (setting
  `include_hidden_in_backups`, default on); see LIMITATIONS #17.

## Rules - keep these
- Updates (`app/updates/`): install only after the user's click, only a Setup whose SHA-256 is
  in a SHA256SUMS.txt signed with a key in `app/updates/keys.py` (Ed25519; private key = GitHub
  secret `UPDATE_SIGNING_KEY`, never in the repo). The worker checks and installs; the window
  only shows state and sends `check_updates` / `install_update` / `cancel_update`.
- Never delete anything from iCloud. Never pass icloudpd options that delete, listen on the
  network, carry secrets or modify originals. `app/security/icloudpd_guard.py` enforces this;
  extend it when icloudpd adds options.
- The Apple ID password lives only in Windows Credential Manager under
  `pyicloud://icloud-password` (icloudpd's own keyring entry). Never on a command line, pipe,
  env var, log, database or file. Verification codes go to icloudpd's stdin.
- A media record is `completed` only after format check + SHA-256 (DB CHECK constraint).
- Never overwrite or delete user files: damaged copies go to `Quarantine\`; an unplugged drive
  must never mark files missing.
- GUI and worker communicate only through SQLite (`worker_commands`, `worker_state`) - no ports.
  The only listener allowed is the bandwidth proxy on 127.0.0.1, during limited backups only.
- One `Database` object per thread (sqlite3 connections are per thread). Snapshot settings on
  the caller's thread before handing work to another thread.
- The visible name is `DISPLAY_NAME` ("iPhotoVault"). `APP_NAME` ("PhotoVault") names the data
  folder, Credential Manager entries, the scheduled task and program files: never change it.
- Windows 10 1809+ is supported: icons fall back to Segoe MDL2 Assets, fonts to Segoe UI.
- "Is the backup complete?" has one answer: `app/services/health.py`. Home, the family table, the
  tray (`accounts[].health`, `overdue`) and `--status` (`backup_state`) all use it. What Home says
  is decided in `app/gui/home_view.py` (plain functions; `tests/test_home_view.py` pins the texts).
- A backup folder is recognised by its `Database\` folder (`LibraryLayout.is_backup()`), or for
  1.1.0 and older by a recorded photo in it. Anything else is refused, never filled.
- icloudpd.exe is a launcher plus a child process: end it only through `IcloudpdProcess.stop()`
  (a job object, `app/downloader/process_tree.py`), never by killing the launcher.
- `flush_to_disk()` comes before a new file is recorded as completed.
- `refused_until` in `worker_state`: Apple asked to be left alone until then; only a person
  ("Back up now", a new sign-in) may try earlier.
- Events that name a photo that was not saved start with `UNAVAILABLE_PREFIX` / `UNREADABLE_PREFIX`
  or keep icloudpd's words; `app/services/not_saved.py` turns them into the "Not saved" list.
- SQL lives in `app/database` (`app/workers/ipc.py` owns the two worker tables).
- Settings that are per account (`apple_id`, `backup_folder`, `icloud_domain`,
  `advanced_data_protection`, `include_hidden_in_backups`, `store_apple_id_password`) are read
  through `AppContext.for_account(id)`, never the global settings.
- Automatic backups need two switches: `auto_sync` (global setting) and `accounts.enabled`
  (per account, 0 for new accounts). Anything that says "automatic" must look at both.
- Windows cannot convert dates before 1970 (`astimezone()` raises OSError): in the GUI use
  `local_time()` / `utc_midnight()` from `app/gui/widgets.py`.
- Be honest about Apple/icloudpd limitations (docs/LIMITATIONS.md); don't fake features.
- Ship no GPL code: HEIC uses pi-heif (decode only), never pillow-heif (its wheels bundle GPL
  x265). After changing requirements.txt run `python scripts/third_party_notices.py`
  (tests/test_notices.py fails while THIRD_PARTY_NOTICES.txt is out of date).
- The app icon is drawn in `app/gui/icons.py`; after changing it run `python scripts/make_icon.py`
  (tests/test_app_icon.py fails while photovault.ico is out of date).

## icloudpd facts verified from its 1.36.2 source
- `--folder-structure` is applied as `structure.format(date)` with ONE argument: layouts must
  use a single placeholder (`{:%Y/%Y-%m}`), never `{:%Y}/{:%Y-%m}`.
- It lists the newest items first and `--until-found` stops at files it already has, so a run
  that was cut short leaves a gap: `SyncRepository.has_gap()` turns the next quick check into a
  full one.
- `--size original` saves photos without their edits; edits need `--size adjusted`
  (`download_edited_versions`, off by default).
- "Downloaded <path>" log lines truncate paths over 96 chars - don't rely on them for paths;
  the indexer scans the backup folder instead.
- The engine run directly prints `version:` lower-case; via the pip launcher `Version:`.
- PyInstaller puts the bundled engine in `_internal\engine\`.
- Edited versions are named `-adjusted`; Live Photo videos `_HEVC.MOV`.
- icloudpd is single-threaded and has no bandwidth option.

## Layout
- `app/` - config, database, security, icloud, downloader, storage, services, scheduler,
  workers, notifications, gui (pages in app/gui/pages).
- `tests/` - pytest; `tests/fake_icloudpd.py` simulates icloudpd (prompts, messages, files).
  GUI tests run offscreen (QT_QPA_PLATFORM=offscreen).
- `installer/` - photovault.spec, PhotoVault.iss. `scripts/build_windows.ps1` builds everything.
- `docs/` - USER_GUIDE, TROUBLESHOOTING, LIMITATIONS, SECURITY, BUILDING.
  Version history: CHANGELOG.md.

## Commands
```
pytest                                   # all tests
python -m app.main --gui                 # window
python -m app.main --worker              # background worker with tray icon
python -m app.main --status              # JSON status (no secrets)
python -m app.main --sign-in             # console sign-in
python -m app.main --sync incremental    # one backup in the foreground
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1 [-SkipTests]
python scripts\clean.py [--dry-run] [--dist] [--all]   # remove caches/build output (never tracked files)
```

Personal notes about the owner's machine and account are in CLAUDE.local.md (not in git).
