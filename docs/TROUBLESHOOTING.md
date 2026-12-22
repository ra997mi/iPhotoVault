# Troubleshooting

Logs: Activity > Logs, or `%LOCALAPPDATA%\PhotoVault\Logs\` (`worker.log` = background
backup, `photovault.log` = window). Passwords, tokens and codes are removed from logs, so
they are safe to share.

Quick status from a command prompt:
```
"%LOCALAPPDATA%\Programs\PhotoVault\photovault-cli.exe" --status
```

| Problem | What to do |
|---|---|
| "iCloud sign-in needed" | Apple ended the session. Account > Sign in, enter the code. |
| "Apple did not accept the Apple ID or password" | Check both on iCloud.com. If you changed your Apple ID password, sign in again with the new one. |
| "Apple is refusing sign-ins from iPhotoVault for now" | Apple answered "503" because there were many sign-ins in a short time (each *Check connection* counts, and so does each sign-in after a reset). Your password was not checked. Wait a few hours (overnight is safest), then press *Sign in* once. Retrying sooner can keep the block going. Automatic backups wait 3 hours before they try again. |
| "iCloud web access is turned off" | iPhone: Settings > your name > iCloud > turn on *Access iCloud Data on the Web*. |
| Code not accepted | Codes expire quickly. Sign in again to get a new one. |
| "Background backup is not running" | Click *Start background backup* on the Home page, or run `photovault-cli --register-startup` and sign out/in of Windows. |
| "Backup drive not available" | Reconnect the drive (same letter) or Settings > Storage > Change folder…. iPhotoVault never marks files missing while the drive is absent. |
| "The backup drive is full" | Free space or move the backup to a larger drive (Settings > Storage > Change folder… with copy). |
| Nothing is backed up automatically | Two switches must be on: Settings > *Back up automatically* and Account > *Include in automatic backups*. Home says which one is off. |
| "Some files could not be downloaded" | They are tried again automatically. Home > *Retry failed downloads* tries now; Activity > *Not saved* lists them with the reason. |
| "N items could not be saved" | iCloud lists these photos but has no complete file for them. Open them on the iPhone or iCloud.com; if they do not open there either, only Apple can help. Activity > *Not saved* names them. |
| "N files are missing" | They were backed up but are no longer in the backup folder, and a full scan did not bring them back. Put them back, or choose *Stop tracking these*: that forgets the records and deletes no file. |
| "This is not your backup folder" | Another disk may have the drive's letter. Connect the right one. If you emptied the folder on purpose, choose it again in Settings > Storage > *Change folder…*, without copying. |
| "No successful backup for N days" | Shown after 7 days, whatever the reason: paused, switched off, sign-in or drive. The line below it, or Activity, says why. |
| "Apple is still preparing this iCloud Photos library" | Happens after iCloud Photos was turned on, and can take hours. iPhotoVault tries again by itself. |
| An edit made on the iPhone is missing | Only originals are saved by default. See "Edited photos" in USER_GUIDE.md. |
| "Last backup did not finish" | It was stopped or interrupted. The next backup walks the whole library to fetch the rest; *Back up now* starts it at once. |
| "Backup could not run" | The backup folder cannot be written to, or the download engine is missing. The notification says which. |
| "No internet connection" | iPhotoVault retries automatically (1, 2, 4… minutes). |
| "The download engine is missing" | Reinstall iPhotoVault; antivirus may have quarantined `_internal\engine\icloudpd.exe`. |
| Downloads stopped after an iCloud change | A newer icloudpd may be needed: update iPhotoVault. `--status` shows the engine version. |
| Files in `Quarantine\` | Damaged or changed copies, kept for inspection. Fresh copies are downloaded automatically; delete the quarantined ones when you're satisfied. |
| Everything is downloaded again | Happens if the folder layout, the file names or the separate Videos / LivePhotos folders were changed in Settings, or the backup folder changed without copying. |
| Videos show a grey tile | Install ffmpeg (e.g. `winget install Gyan.FFmpeg`) for video thumbnails. |

## Running a backup in a console (for detailed output)
```
photovault-cli --sign-in
photovault-cli --sync incremental      (or full_scan, retry_failed, rescan, verify, albums)
```

## Removing everything
1. Uninstall iPhotoVault (Windows Settings > Apps). It asks whether to remove iPhotoVault's own
   data too; answer **Yes** to forget the accounts, iCloud sign-ins and saved passwords and to
   delete the records, logs and thumbnails. **No** (the default) keeps them for a new install.
2. If you answered No and change your mind: delete `%LOCALAPPDATA%\PhotoVault`, and in
   Credential Manager > Windows Credentials remove `pyicloud://icloud-password`.
3. Your backup folders are never removed by iPhotoVault: delete one only if you really mean to.
