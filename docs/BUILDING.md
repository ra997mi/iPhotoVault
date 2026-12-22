# Building iPhotoVault

Requirements: Windows 10 or 11 x64, Python 3.12 (`winget install Python.Python.3.12`),
Inno Setup 6 (`winget install JRSoftware.InnoSetup`).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

The script:
1. creates `.venv` and installs `requirements-dev.txt`;
2. runs the full test suite (stops on failure; `-SkipTests` to skip);
3. downloads the icloudpd 1.36.2 Windows wheel from PyPI, **verifies its SHA-256**, and extracts
   the engine to `build\engine\icloudpd.exe`;
4. runs PyInstaller (`installer\photovault.spec`) -> `dist\PhotoVault\`
   (`PhotoVault.exe` window + worker, `photovault-cli.exe` console tools, `_internal\engine\icloudpd.exe`);
5. zips a portable build and compiles the installer with Inno Setup.

Or push a `v*` tag / run the **build-windows** GitHub Actions workflow to get the installer
and portable zip as build artifacts. A `v*` tag also publishes them as a GitHub release
(notes taken from that version's section in `CHANGELOG.md`). The **tests** workflow only
runs when started by hand (Actions > tests > Run workflow).

## Installer files
- `installer\photovault.spec` - PyInstaller: `PhotoVault.exe` (window + background worker, no
  console), `photovault-cli.exe` (console tools) and the bundled `_internal\engine\icloudpd.exe`.
- `installer\PhotoVault.iss` - Inno Setup 6: per-user install (no admin), Start menu + optional
  desktop shortcut, optional start-at-sign-in task, and an uninstaller that asks whether to
  remove iPhotoVault's own data (No by default) and never deletes backup folders.

## Signing updates
The app installs an update only if the release's `SHA256SUMS.txt` is signed with the
update key and the Setup's SHA-256 matches it. A tagged release therefore fails unless
the signing key is set up. Once, before the first release with the updater:
1. Run `python scripts\make_update_key.py`. It prints a private and a public key and saves
   nothing.
2. Store the private key as the repository secret `UPDATE_SIGNING_KEY` (Settings > Secrets
   and variables > Actions) and keep a copy offline. Never commit it.
3. Put the public key into `PUBLIC_KEYS` in `app\updates\keys.py` and commit that.

If the private key is ever lost, make a new pair, add the new public key next to the old
one, and release; people on older versions install that release by hand once.

## Making a release
1. Set the new version in `app\__init__.py`, `pyproject.toml` and `installer\PhotoVault.iss`
   (`AppVersion`).
2. In `CHANGELOG.md` rename `## Unreleased` (or `## X.Y.Z (not released yet)`) to `## X.Y.Z (date)`: the release notes are taken
   from the section with that number.
3. Run the full test suite, commit, and push the tag `vX.Y.Z`. GitHub Actions tests, builds,
   signs and publishes the release; installed copies are offered it within a day.

## Updating icloudpd
1. Read its changelog for changed options or messages.
2. Update the pin in `requirements.txt`, the version and wheel SHA-256 in
   `scripts\build_windows.ps1`, and `MIN_SUPPORTED_VERSION` in `app\security\icloudpd_guard.py`.
3. Re-check new options against the guard (anything that deletes, listens on the network or
   takes secrets on the command line must be added to the forbidden list).
4. Re-check message texts used in `app\icloud\output_parser.py`.
5. Copy the same version of its iCloud client for the iCloud page: `scripts\vendor_pyicloud.py`
   (the steps are at the top of that file). Never edit `app\vendor` by hand.
6. Run `python scripts\third_party_notices.py` and the full test suite.

## Development
```powershell
py -3.12 -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest                       # all tests in parallel (pytest-xdist, -n auto); simulated icloudpd, no Apple account
pytest -n 0 tests\test_x.py  # one at a time, e.g. to debug or use a breakpoint
python scripts\clean.py      # remove caches and build leftovers (--dry-run to preview)
python -m app.main --gui     # window
python -m app.main --worker  # background worker with tray icon
```
