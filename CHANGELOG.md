# Changelog

## Unreleased
**Backups**
- A backup that was cut short is finished by the next one. iCloud lists the newest items first
  and a quick check stops at files it already has, so the older rest could be skipped until the
  weekly full check.
- More file types are recognised and checked (AVIF, JPEG XL, more RAW, MKV, MTS, WebM, ...), and
  a file whose contents do not match its name's extension is no longer called damaged.
- Photos taken before 1970 no longer cause errors.
- Files that cannot be read, and damaged files that cannot be moved to `Quarantine\`, are
  reported. A folder that cannot be read never makes its files "missing".
- A missing backup folder is not created again once it has held a backup.
- Changing the backup folder: refused while the old folder is absent; a copy that was stopped
  goes on where it was; files already there are compared by content. A folder holding other
  photos is refused.
- After Apple's "503" answer the next automatic try waits 3 hours.

**Background backup**
- Pause, Stop and "no internet" no longer lose a backup you asked for. "Back up now" always
  looks in iCloud, also when the weekly library check is due.
- "Backup could not run" is notified when the folder is not writable or the engine is missing.
- No empty console window when Windows starts.
- An update started from the app keeps your choice about starting with Windows.
- Uninstalling with "Yes, remove my data" no longer leaves an empty data folder behind.

**Sign-in**
- Cancel works during the first moments of a sign-in. A mistyped password no longer replaces the
  saved one.

**Window**
- Home says when there is no backup yet, when the last one did not finish and when files could
  not be downloaded, instead of "Your photos are backed up"; it names the automatic-backup switch that is off,
  and shows the next backup of the account you are looking at.
- Backup buttons lead to the sign-in page when the account must sign in first.
- "Include in automatic backups" is saved at once, on the Account page and in the setup.
- My Backup: "Edited versions" can be searched; date filters and month headings use this PC's
  time; the details panel no longer shows a photo of another account.
- iCloud page: "only items not in backup" keeps looking when few are found; ticks are up to date
  after a backup; the page loads again after a new sign-in.
- Closing the "Change folder" window with Esc or X stops the copy.

## 1.1.0 (2026-12-20)
- **Updates.** Once a day iPhotoVault checks GitHub for a newer version (Settings > Windows >
  "Check for updates automatically"; About > "Check for updates"). Home shows "iPhotoVault X.Y.Z
  is available" with What's new, Update now and Not now. After Update now, the background
  backup waits for a running backup (or stops it if you choose), downloads the installer,
  checks it against the release's signed checksum file, installs it silently and reopens
  iPhotoVault - also if the window was closed. Nothing is installed without your click, and
  nothing that fails the check is ever run. Portable copies get a Download link instead.
- My Backup: the Photos / Videos / Albums tabs no longer lose their labels when the details
  panel opens; the details panel scrolls inside itself.

## 1.0.0 (2026-12-19)
First release of iPhotoVault.
