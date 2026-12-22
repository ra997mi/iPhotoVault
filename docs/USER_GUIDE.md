# iPhotoVault user guide

Runs on Windows 10 (version 1809 or later) and Windows 11. On Windows 10 the app uses
Windows 10's own fonts and icons, so it looks slightly different.

## First start
1. **Install** with `iPhotoVault-Setup-x.y.z.exe`. No administrator rights are needed. Leave
   "Start background backup when I sign in to Windows" ticked.
   The installer is not code-signed yet, so Windows may show "Windows protected your PC".
   Click **More info**, then **Run anyway**.
2. **The setup wizard** opens on the first start and asks one thing per step:
   - **Account:** the Apple ID (and a name such as "Sara"). Tick *Advanced Data Protection*
     if the account uses it.
   - **Backup folder:** it suggests a folder on the drive with the most free space, e.g.
     `E:\iPhotoVault\Sara`, and shows the free space. Any internal disk, USB drive or mapped
     network drive works.
   - **Sign in:** the password, then the 6-digit code your iPhone shows (or "Text me at …").
     "Sign in later" is fine too: sign in on the Account page when you are ready.
   - **Ready:** tick "Back up automatically" if you want backups to run by themselves, then
     **Start first backup**. The first backup downloads your whole library and can take hours
     or days for large libraries; you can close the window - it continues in the tray.

## Finding your way
The sidebar has six places:

| Place | What is there |
|---|---|
| Home | Is everything backed up? One button for what to do next, and the numbers |
| iCloud | Look through your iCloud library (look only) |
| My Backup | The photos, videos and albums on this PC (tabs) |
| Activity | What is not saved and why, every backup run (Backups), and the Logs |
| Account | Sign-in, backup folder and options of this account (Account); all Apple IDs and cameras (Devices) |
| Settings | Settings for every account, Storage, About |

Settings shows the common choices first; timeouts, checks, file names and log detail are
under **Advanced settings**.

In My Backup and on the iCloud page: **Ctrl+F** searches, the arrow keys move, **Space** or
**Enter** opens the selected item and **Esc** closes the details. The slider next to the
item count makes the tiles smaller or larger.

Starting iPhotoVault while its window is already open brings that window to the front. A
click on the tray icon opens the window; right-click shows the status, Back up now and Pause.

The card at the top shows whose backup you are looking at. Click it to switch to another
person, add an account or open the account's details. The small dot next to the name
iPhotoVault is green while the background backup runs (point at it for details).

## Automatic backups: two switches
Backups run by themselves only when **both** are on:
1. **Settings > Back up automatically** - for the whole app. Press **Save** after changing it.
2. **Account > Include in automatic backups** - for this account. It is saved at once.

New accounts start with the second one off, unless you tick "Back up automatically" in the
setup wizard. When backups do not run by themselves, Home says which switch is off. **Back up
now** works either way.

## What happens next
- Every 30 minutes (Settings) iPhotoVault checks iCloud for new photos and videos.
- Once a week it walks the whole library; every 7 days it re-checks every file on disk.
- Each file is checked and its SHA-256 recorded before it counts as backed up.
- While a backup runs, new photos and videos appear under My Backup (Photos, Videos and Albums)
  a few seconds after they are downloaded - no need to switch pages.
- If a backup is cut short, the next one walks the whole library again, so nothing is left out.
- Nothing is ever deleted from iCloud, and nothing on your disk is overwritten.

## Edited photos
By default the backup keeps the **originals**: a photo you cropped or changed on the iPhone is
saved as it was taken, without the edit. To keep the edited version as well, turn on Settings >
**Also download edited versions**, press **Save**, then Home > **Details** > **Check the whole
library** so that older photos get theirs too. Edited versions are saved next to the original
with `-adjusted` in the name.

## Folder layout
```
E:\iPhotoVault\
  Photos\2025\2025-06\IMG_1234.HEIC   (+ IMG_1234.HEIC.xmp metadata)
  Videos\2025\2025-06\IMG_1250.MOV
  LivePhotos\2025\2025-06\IMG_1234_HEVC.MOV
  Hidden\        your iCloud Hidden album, with its own Photos\, Videos\, LivePhotos\
  Quarantine\    damaged copies, moved aside (iPhotoVault downloads them again)
  Database\      copy of iPhotoVault's database
```

Items in iCloud's **Hidden** album are backed up too, into `Hidden\`, so they stay apart
from the rest on disk. Turn this off for an account on its Account page ("Also back up the
Hidden album"). Turning it off stops new Hidden items being downloaded; files already in `Hidden\`
are kept and still checked.

To see only Hidden items, open **Albums** and pick **Hidden** at the top of the list. It
appears once at least one Hidden item has been backed up. Hidden items also appear on the
Photos and Videos tabs of My Backup, and the details panel says "Hidden in iCloud: Yes" for them.

## Buttons
| Button | What it does |
|---|---|
| Home > Back up now | Check iCloud now (the first time: the whole library) |
| Home > Pause / Resume | Stop backups until you resume. A backup you asked for waits and runs afterwards |
| Home > Retry failed downloads | Try all failed files again now (shown only when there are some) |
| Home > Check the whole library | Walk the whole library and download whatever is missing |
| Activity > Sync now, Retry failed | The same as on Home |
| Activity > Full rescan | Walk the whole library and re-check every file on disk |
| Activity > Verify library | Re-check files on disk only (no internet) |
| Activity > Refresh albums | Read again which photos are in which album |
| Activity > Stop / Restart | Stop the backup that is running, or stop it and start it again |

Backup buttons open the Account page when the account must sign in first.

## Notifications
Windows notifications for: backup complete, new photos, sign-in needed, download failures,
backup could not run, drive almost full, drive unavailable, internet lost, backup resumed. Choose
which in Settings > Windows ("When new photos are found" is off by default).

## Updates
Once a day iPhotoVault asks GitHub whether a newer version exists (only the version number
it runs is sent). When there is one, Home shows **iPhotoVault X.Y.Z is available**:
- **What's new** shows that version's notes.
- **Update now** installs it. If a backup is running you choose: update when it finishes, or
  stop it and update now. The update carries on in the background even if you close the
  window; iPhotoVault closes for a moment and opens again. Your accounts, settings, saved
  passwords and backups are not touched. **Cancel update** stops it while it is waiting or
  downloading.
- **Not now** hides the banner until the next version.

About > **Check for updates** checks at once. Settings > Windows > **Check for updates
automatically** turns the daily check off. The portable zip is not updated in place: it
offers **Download**, which opens the release page.

## Accounts
iPhotoVault can back up several people's iCloud libraries, for example your family's. Each
account has its own backup folder and its own saved password.
- **Add:** open the account box at the top of the window and choose "Add account...". The same
  setup wizard asks for the Apple ID, a name (such as "Sara"), the backup folder and the
  sign-in. The folder must be different from every other account's folder, and may not be
  inside one or contain one. Automatic backups stay off unless you tick them in the wizard (or
  later: "Include in automatic backups" on the Account page).
- **Switch:** pick the account at the top of the window. The pages show one account at a time;
  scheduled backups run for all enabled accounts, one after another.
- **Remove:** Account > Remove account. This forgets the sign-in, the saved password and
  iPhotoVault's records for that account. The photos already in its backup folder are never
  deleted.
- **Codes:** when an account needs a verification code, Apple sends it to that person's
  devices, not yours. Ask them to read it out, then enter it for that account.

From the command line, add `--account APPLE_ID` to `--sync`, `--sign-in`, `--set-backup-folder`,
`--save-password` or `--forget-password`. With only one account it can be left out.
`--status` lists every account.

## Looking at your iCloud library
The **iCloud** page shows the selected account's iCloud photos and videos, newest first, before
you back them up. It only looks: nothing is changed in iCloud and nothing is saved into the
backup.
- Pick **Library**, **Hidden** or an album at the top. A tick on a tile means a file with the
  same name and size is already in this account's backup. "Show only items not in backup"
  hides those.
- Double-click a photo to see it larger. Double-click a video and press **Play video** to watch
  it inside the app (play/pause, seek, volume). Videos stream from iCloud, so they need an
  internet connection; if one stops, press **Try again**.
- It uses the account's existing sign-in and never asks for a password or code. If the sign-in
  has expired, it offers a **Sign in** button that opens the Account page.

## Clear cache and reset
Settings > Maintenance:
- **Clear cache** deletes thumbnails and temporary files (rebuilt when needed). Photos, backup
  records and sign-ins stay.
- **Reset iPhotoVault** (type `RESET` to confirm) forgets every account - backup records, iCloud
  sign-ins, saved passwords - and restores default settings, like a new install. Backup folders,
  the files in them and iCloud are never touched. Pause any running backup first.

If you delete a backup folder yourself, iPhotoVault keeps showing its photos: a missing folder
looks the same as an unplugged drive, so nothing is forgotten. Use Reset (or remove the account)
to start fresh.

## When Apple asks for a code again
Every so often Apple ends the session. You'll get a notification "iCloud sign-in needed".
Open iPhotoVault > Account > Sign in, enter the code. Backups continue by themselves.

See TROUBLESHOOTING.md if something doesn't work.
