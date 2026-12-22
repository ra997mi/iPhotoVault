# iPhotoVault

Private backup of iCloud Photos (photos, videos, Live Photos, RAW) to a Windows 10 or 11
PC or an external drive. No Mac, no iPhone app, no third-party cloud. Nothing is ever deleted
from iCloud, and nothing on your disk is overwritten.

> **Version 1.2.0.** All features are built and covered by over 800 automated tests against a
> simulated iCloud; it builds and passes them on Windows 11. Version 1.1.0 was also tested with
> a real Apple account (sign-in, two-step verification and backups). As with any backup, open
> some of your own photos and videos before you rely on it. Read `docs/LIMITATIONS.md`.

| Home | My Backup | Settings (dark) |
|---|---|---|
| ![Home: is everything backed up, and one button for what to do next](docs/images/home.png) | ![My Backup: photos by month, details of the selected one](docs/images/my-backup.png) | ![Settings in dark mode](docs/images/settings-dark.png) |

(The pictures come from the automated tests, so the photos are coloured test images.)

## Download
Get the latest version from **[Releases](https://github.com/ra997mi/iPhotoVault/releases/latest)**:
- `iPhotoVault-Setup-x.y.z.exe` - the installer (no administrator rights needed). Installed
  copies update themselves.
- `iPhotoVault-x.y.z-portable.zip` - runs from a folder; download new versions by hand.

The installer is not code-signed yet, so Windows may show "Windows protected your PC". Click
**More info**, then **Run anyway**. To check the file first, compare its SHA-256
(`Get-FileHash iPhotoVault-Setup-x.y.z.exe`) with `SHA256SUMS.txt` on the same release page.

Then follow `docs/USER_GUIDE.md`.

**Needs:** Windows 10 (version 1809 or later) or Windows 11, and an Apple ID with iCloud Photos.
With Advanced Data Protection on, "Access iCloud Data on the Web" must be turned on in the
iPhone's iCloud settings (see `docs/LIMITATIONS.md`).

## Features
- Backs up the originals of photos, videos, Live Photos and RAW, including the **Hidden** album.
  Edited versions too, when you turn that on (Settings > "Also download edited versions").
- **Several Apple accounts**, each with its own backup folder and schedule.
- **Runs in the background** from Windows sign-in, with a tray icon and notifications.
- **iCloud page:** browse your iCloud library and play videos without downloading them, with
  ticks on what is already backed up.
- Browse the backup by month, album, photos or videos; damaged copies are kept apart in
  `Quarantine\`, never overwritten.
- Download speed limit, light and dark theme, and **automatic updates** (signed, installed
  only when you click).

## Privacy
- Your Apple ID password is kept only in Windows Credential Manager - never in a file, log or
  the database.
- It talks only to Apple (for your photos) and GitHub (to check for updates). No third-party
  cloud, no account of ours, no telemetry.
- Nothing is ever deleted from iCloud. Details: `docs/SECURITY.md`.

## How it works
iPhotoVault downloads originals straight from Apple's servers using
[icloudpd](https://github.com/icloud-photos-downloader/icloud_photos_downloader) (MIT), so
*Optimize iPhone Storage* doesn't matter and the iPhone can be off. A background worker
(started at Windows sign-in, with a tray icon) checks for new media every 30 minutes. Every
file is format-checked and SHA-256 hashed before it counts as backed up.

## Documentation
What changed in each version: `CHANGELOG.md`.

| File | Contents |
|---|---|
| `docs/USER_GUIDE.md` | Setting up and using iPhotoVault |
| `docs/TROUBLESHOOTING.md` | Common problems, command-line tools, full removal |
| `docs/LIMITATIONS.md` | What Apple and icloudpd do and don't allow |
| `docs/SECURITY.md` | Where secrets live, log redaction, blocked icloudpd options, network |
| `docs/BUILDING.md` | Build, installer, updating icloudpd, development |
| `docs/sample-settings.json` | The settings with their defaults |

## Development
Build the installer and portable zip yourself:
`powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1` -> `dist\` (see
`docs/BUILDING.md`).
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

iPhotoVault is an independent project. It is not made, endorsed or supported by Apple.
Apple, iCloud, iPhone and Live Photos are trademarks of Apple Inc.
