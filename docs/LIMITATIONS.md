# Known limitations (honest list)

Last reviewed: 22 December 2026, against icloudpd 1.36.2 (source and Windows build).

## Apple and iCloud

1. **There is no official Apple API for iCloud Photos on Windows.** icloudpd uses the same
   web service as iCloud.com. Apple can change it without notice, and downloads may stop
   until icloudpd is updated. iPhotoVault pins a tested icloudpd version, checks it at startup,
   and reports "untested version" if a different one is found. Apple's own supported route,
   the *iCloud for Windows* app, remains a fallback if icloudpd breaks.
2. **Two-factor sign-in cannot be automated.** Apple ends the trusted session from time to time
   (often around two months; Apple decides). A person must then enter a code. iPhotoVault
   notices, stops immediately (so your iPhone isn't prompted every 30 minutes), notifies you,
   and pauses backups until you sign in again.
3. **Advanced Data Protection.** With ADP on, tick "My account uses Advanced Data Protection"
   when signing in; you then approve a web-access request on an Apple device. If "Access iCloud
   Data on the Web" is off on the iPhone, sign-in fails with a message saying so.
4. **Security keys.** icloudpd 1.36 supports Apple IDs protected by hardware security keys
   (you touch the key when asked). This path is **untested** with iPhotoVault on Windows.
5. **Items not yet in iCloud.** With *Optimize iPhone Storage* the originals live in iCloud, so
   iPhotoVault downloads from Apple's servers and the iPhone can be off or away. A photo the
   iPhone hasn't uploaded yet (it uploads on Wi-Fi, often while charging) can't be backed up
   until it reaches iCloud. "Recently Deleted" is not downloaded.
6. **Shared Albums and Shared Libraries** are not backed up (iPhotoVault uses the main library).
7. **Which iPhone took a photo** isn't reported by iCloud. Devices shows camera models read
   from the photos themselves (EXIF). Several iPhones on one Apple ID share one library.
8. **Integrity checking.** Apple exposes no checksum for originals. iPhotoVault checks that
   each file is a real image/video container (catches truncated files and error pages),
   records its SHA-256, and later detects corruption on your disk by re-hashing. It cannot
   prove the bytes are identical to Apple's copy beyond that.

## icloudpd

9. **One download at a time.** icloudpd's thread option is deprecated and fixed at 1, so
   iPhotoVault has no "concurrent downloads" setting.
10. **Speed limit uses a local proxy.** icloudpd has no speed-limit option and Windows' QoS
    policies only limit uploads. With a limit set, iPhotoVault runs a tunnel proxy on
    127.0.0.1 (random port, only during the backup, only to Apple hosts). Untested against
    the real iCloud service; if icloudpd ignored the proxy, downloads would simply run unlimited.
11. **Filenames.** icloudpd decides filenames. The `YYYY-MM-DD_original` prefix from the brief
    is not possible without renaming files afterwards, which would make icloudpd download
    everything again. Dates are expressed through the folder layout (`2025\2025-06\`)
    instead, and an "original name + short iCloud ID" option is offered.
12. **No separate RAW folder.** RAW/DNG files stay next to their photos in `Photos\`; they are
    classified as RAW in the database and the browser.
13. **Album membership** comes from listing each album with icloudpd (one listing per album
    during full scans). Built-in views (All Photos, Recently Deleted, Hidden) are skipped.
    A Hidden item that is also in one of your albums is not recorded as a member of that
    album (album listings are matched against the main folders, not `Hidden\`).
14. **Record keys.** icloudpd doesn't report Apple's asset IDs, so iPhotoVault keys records by
    the file's path in the backup folder. Changing the folder layout or naming after the first
    backup therefore makes icloudpd download everything again (the Settings page warns).
15. **"Pending" is approximate.** icloudpd reports how many items the library has, not which
    ones are missing locally; the dashboard estimates pending items from that.
16. **Pause** stops the current icloudpd run. The file being downloaded at that moment starts
    again from the beginning when you resume; finished files are kept.
17. **Hidden album = a second icloudpd run.** icloudpd's whole-library listing leaves out
    Hidden items, and asking for an album replaces the whole library, so each backup runs
    icloudpd twice: the library, then `--album Hidden` into `Hidden\`. The second run is
    skipped when the first ends with a sign-in problem, a full disk, a cancel or an error.
    If an item is un-hidden on the iPhone, the next backup also saves it under `Photos\`;
    the copy in `Hidden\` is kept (iPhotoVault never deletes files).
18. **Live updates during a backup.** Each file is checked and appears in the app a few seconds
    after icloudpd reports it. icloudpd shortens paths over 96 characters in its messages;
    iPhotoVault rebuilds them from the backup folder, but if a folder or file name is so long
    that even the end of the path is cut, that file appears only when the backup finishes.

## Windows

- **Long paths.** Windows normally allows 260 characters for a path. A photo whose path in the
    backup folder would be longer cannot be saved; Activity > *Not saved* then shows it. A short
    backup folder such as `E:\iCloud` avoids this.

19. **Task Scheduler, not a Windows Service.** A service can't read your Credential Manager
    entries. The background worker runs as a per-user task at sign-in, so backups run while
    you're signed in to Windows (also with the iPhotoVault window closed).
20. **Database location.** The database lives in `%LOCALAPPDATA%\PhotoVault\Database`, not
    in the backup folder, so it stays available when an external drive is unplugged. A copy is
    written to `<backup>\Database\` after a successful backup that changed something, and at least once a day.
21. **Video thumbnails** need ffmpeg. Without it, videos show a placeholder tile (they still
    open in your normal player).

## Testing and building

22. **Tested with one real iCloud account.** Sign-in, two-step verification and backups were
    tried with a real Apple account; the automated tests use a simulated icloudpd that
    reproduces the real program's messages, prompts and file behaviour. Libraries differ, so
    check your own backup (open some photos and videos, and compare the counts with iCloud).
23. **Windows only.** The automated tests run on Windows 11 (Python 3.12 and 3.13). Parts
    that need a person are checked by hand: the tray icon and notifications, Task Scheduler
    registration and the installer.
24. **The installer is built on Windows** (PyInstaller does not cross-compile).

## Multiple accounts

25. **No privacy between accounts on one Windows user.** All accounts share your Windows
    login, the iPhotoVault database and the Credential Manager. Anyone who can open iPhotoVault
    can switch to any account and see its photos. Separate people who need real privacy should
    use separate Windows users.
26. **One backup at a time.** Accounts are backed up one after another, not in parallel, so a
    large first backup for one account delays the others.
27. **Each person signs in on their own.** Apple sends the verification code to the trusted
    devices of the Apple ID being signed in, so the family member whose account it is must be
    present (or send you the code) to sign in, and again whenever Apple asks to sign in anew.

## iCloud page

28. **Badges are a guess by name and size.** "In backup" means a file with the same name and
    size is in this account's backup; a renamed or re-encoded copy is not recognised.
29. **Videos play Apple's smaller H.264 copy**, streamed from iCloud, not the full-quality
    original (which is what the backup keeps). Playback needs an internet connection. The
    moving part of Live Photos is not played.
30. **Advanced Data Protection:** Apple allows this kind of access only while "Access iCloud
    Data on the Web" is turned on for the account.

## Updates

31. **Installed copies only.** The portable zip and copies run from source are not updated in
    place; the portable copy offers a Download link to the release page.
32. **Updates come from GitHub.** Without access to github.com no update is found or
    installed. The check is skipped quietly and tried again later.
33. **Versions before 1.1.0 have no updater.** Install 1.1.0 by hand once.
34. **A Setup that fails is not retried by itself.** If the silent install does not finish
    (a file in use, antivirus, a full disk), iPhotoVault shows "The update did not finish
    installing" at its next start; click Try again, or install the Setup by hand. Setup opens the
    installed version again after a failure. If it cannot (it was ended from outside), no backups
    run until you open the app or sign in to Windows again.
