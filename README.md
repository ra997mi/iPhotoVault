# iPhotoVault

Private backup of iCloud Photos (photos, videos, Live Photos, RAW, edits) to a Windows 10 or 11
PC or an external drive. No Mac, no iPhone app, no third-party cloud. Nothing is ever deleted
from iCloud, and nothing on your disk is overwritten.

> **Version 1.1.0.** All features are built and covered by 521 automated tests against a
> simulated iCloud; it builds and passes them on Windows 11. It has also been tested with a
> real Apple account (sign-in, two-step verification and backups). As with any backup, open
> some of your own photos and videos before you rely on it. Read `docs/LIMITATIONS.md`.

| Home | My Backup | Settings (dark) |
|---|---|---|
| ![Home: is everything backed up, and one button for what to do next](docs/images/home.png) | ![My Backup: photos by month, details of the selected one](docs/images/my-backup.png) | ![Settings in dark mode](docs/images/settings-dark.png) |

(The pictures come from the automated tests, so the photos are coloured test images.)

## How it works
PhotoVault downloads originals straight from Apple's servers using
[icloudpd](https://github.com/icloud-photos-downloader/icloud_photos_downloader) (MIT), so
*Optimize iPhone Storage* doesn't matter and the iPhone can be off. A background worker
(started at Windows sign-in, with a tray icon) checks for new media every 30 minutes. Every
file is format-checked and SHA-256 hashed before it counts as backed up.

## Get it
- Build: `powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1`
  -> `dist\iPhotoVault-Setup-1.1.0.exe` and a portable zip (see `docs/BUILDING.md`), or run the
  **build-windows** GitHub Actions workflow.
- Then follow `docs/USER_GUIDE.md`.

## Documentation
What changed in each version: `CHANGELOG.md`.

| File | Contents |
|---|---|
| `docs/USER_GUIDE.md` | Setting up and using PhotoVault |
| `docs/TROUBLESHOOTING.md` | Common problems, command-line tools, full removal |
| `docs/LIMITATIONS.md` | What Apple and icloudpd do and don't allow |
| `docs/SECURITY.md` | Where secrets live, log redaction, blocked icloudpd options, network |
| `docs/BUILDING.md` | Build, installer, updating icloudpd, development |
| `docs/sample-settings.json` | Every setting with its default |

## Development
```powershell
py -3.12 -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest
python -m app.main --gui
```

## License
MIT - see `LICENSE`. The open-source parts it ships (icloudpd, Qt/PySide6, FFmpeg, Pillow,
pi-heif with libheif and libde265, keyring and others) keep their own licenses; all of them
are listed with their full texts in `THIRD_PARTY_NOTICES.txt` (also under Settings > About).
After changing `requirements.txt`, run `python scripts/third_party_notices.py`.
