# Changelog

## 1.2.0 (not released yet)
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
- After Apple's "503" answer the next automatic try waits 3 hours, also after a restart, "Resume"
  or a changed interval. A library that Apple is still preparing is tried again after 30 minutes.
- **Photos that icloudpd leaves out without an error are noticed.** Before, the backup said that
  everything was saved.
- **Pause and Stop really stop the download.** Only icloudpd's launcher was ended, and the
  download itself went on in the background.
- **Another disk with the backup drive's letter is not used:** "This is not your backup folder".
  If you emptied the folder on purpose, choose it again.
- New files are written to the disk for good before they count as backed up, so a power cut
  cannot leave a record of a file without its contents.
- An incomplete list from iCloud makes the next backup a full one, and the Hidden album is still
  backed up.
- No backup runs while its folder is being changed.
- A drive that turns out to be full or read-only during a download is tried again at the normal
  interval, not every minute.
- The database is copied to the backup folder when something changed and once a day, not after
  every run (2.2 s and 47 MB each time with 100,000 photos).

**Background backup**
- Pause, Stop and "no internet" no longer lose a backup you asked for. "Back up now" always
  looks in iCloud, also when the weekly library check is due.
- "Backup could not run" is notified when the folder is not writable or the engine is missing.
- A warning after 7 days without a successful backup: on Home, in the tray and as a notification.
- "Backup complete" is only said when nothing is missing. The tray says the same as Home.
- An unreachable network no longer makes the window say "Background backup is not running".
- A command that fails no longer drops the commands behind it, and a crashed run no longer stays
  "Running" in Activity.
- After an update that failed, the installed version opens again and backups go on.
- No empty console window when Windows starts.
- An update started from the app keeps your choice about starting with Windows.
- Uninstalling with "Yes, remove my data" no longer leaves an empty data folder behind.

**Sign-in**
- Cancel works during the first moments of a sign-in. A mistyped password no longer replaces the
  saved one.

**Privacy**
- Logs and events hide everything in a web address but the server name (Apple's signed links),
  and events are masked like the logs.
- icloudpd works in a folder of its own that is deleted afterwards. It could leave photo details
  with signed links behind.

**Window**
- **Activity > Not saved** lists every photo that is not in the backup, and why.
- Home says "N files are missing" for as long as they are, with "Stop tracking these".
- Home stays quick with large libraries (100,000 photos: 594 ms before, 17 ms now, each second).
- Signing out no longer freezes the window, and says so when it did not work.
- About shows an available update also after "Not now".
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
