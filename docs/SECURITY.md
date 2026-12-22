# Security

## Secrets

| Secret | Where it is stored | Notes |
|---|---|---|
| Apple ID password | Windows Credential Manager, entry `pyicloud://icloud-password` with your Apple ID as user name - the entry icloudpd itself reads | If "remember" is off, it is stored only for the duration of the sign-in and then deleted. Removable with Sign out or `--forget-password`. |
| Fallback if Credential Manager fails | DPAPI-encrypted file in `%LOCALAPPDATA%\PhotoVault\Secrets` | Bound to your Windows account; useless on another PC or account. Filename is a hash, not the Apple ID. |
| iCloud session cookies (written by icloudpd) | `%LOCALAPPDATA%\PhotoVault\Session` | Plain files, protected by your user-profile permissions. Anyone with your Windows account can read them; that is the same trust level as your browser's cookies. |

With several accounts there is one Credential Manager entry per Apple ID (the Apple ID is the
user name), and each account keeps its session cookies in its own folder under
`Session\accounts\`. Removing an account deletes its entry and its session files: an
account added in the app loses its whole folder under `Session\accounts\`; the account
set up before multi-account support loses only its own cookie and session files from the
shared `Session` folder.

iPhotoVault refuses to store secrets if no secure store exists. It never falls back to
plaintext.

The password never appears on a command line, in a pipe, in an environment variable or in
a file written by iPhotoVault. Verification codes are written to icloudpd's standard input and
registered with the log redactor.

The database stores only a *reference* to the credential entry (`accounts.authentication_reference`).
A test (`test_account_service_never_puts_password_in_db`) dumps the whole database and checks
that the password is absent.

## Logs

Every log handler runs through `RedactingFilter`:
- secrets passed through the credential store are masked wherever they appear;
- `password=`, `token=`, `X-Apple-*` headers, cookies, `Authorization`/`Bearer` values,
  six-digit verification codes and `--password` arguments are masked;
- web addresses keep only the server name: Apple's signed links open a photo without a sign-in;
- email addresses are shortened to `j***@example.com`;
- exception tracebacks are redacted too.

## icloudpd

`app/security/icloudpd_guard.py` blocks, before launch:
- anything that deletes from iCloud: `--auto-delete`, `--delete-after-download`,
  `--keep-icloud-recent-days`, `--delete-list*`, `--prune-orphans*`;
- network listeners: `--webui-api`, `--webui-host`, `--mfa-provider webui`,
  `--password-provider webui` (icloudpd's web UI binds to `0.0.0.0` by default);
- secrets on the command line: `-p/--password`, `--password-provider parameter`,
  SMTP credentials, `--notification-script`;
- `--ignore-indexing-state` (can produce an incomplete listing);
- `--set-exif-datetime` (modifies downloaded originals).

Every forbidden option has its own test.

## Files and paths

- Filenames from iCloud are untrusted. icloudpd, not iPhotoVault, chooses the file names on disk
  and removes the characters Windows forbids.
- iPhotoVault only records, checks and moves files that it finds inside the backup folder.
- iPhotoVault does nothing special for paths longer than Windows' usual limit of 260
  characters. A photo whose path gets too long can fail to download; it is then counted as
  failed. Choose a backup folder with a short path.

## Network

- iPhotoVault talks only to Apple (through icloudpd and the iCloud page) and to GitHub (to
  check for updates, see Updates below). No third-party cloud, no telemetry, no router
  changes.
- The GUI and the background worker communicate through the database (a commands table and a
  status table), so there is no listening port.
- The one exception: with a download speed limit set, a throttling tunnel proxy listens on
  **127.0.0.1 only**, on a random port, **only while a backup runs**, and only tunnels to Apple
  hosts on port 443 (everything else gets 403). Traffic stays TLS end to end.
- The connectivity check opens a TCP connection to www.icloud.com:443 (no data sent).

## Updates
- Checking sends one HTTPS request to `api.github.com` for the latest release of
  `ra997mi/iPhotoVault`, with `User-Agent: iPhotoVault/<version>`. Nothing about you, your
  accounts or your files is sent.
- Only release files under `https://github.com/ra997mi/iPhotoVault/releases/download/` are
  used. The release's `SHA256SUMS.txt` must carry an Ed25519 signature made with the update
  key; the public key is built into the app (`app/updates/keys.py`), the private key exists
  only as a GitHub Actions secret and offline. The installer's name must match the offered
  version and its SHA-256 must match the signed list. Anything else: the download is deleted
  and nothing runs.
- Nothing is installed without a click on Update now. The installer runs per user (no admin)
  with `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /RELAUNCH=1` from
  `%LOCALAPPDATA%\PhotoVault\Temp\Updates`.
- No listening port is opened; the window and the background backup talk through the
  database as for everything else.

## Database

The database holds no secrets. It does hold filenames, capture dates and your Apple ID, so it
lives in your user profile. The database snapshot saved inside an account's backup folder
holds only that account's records, never another account's. Windows' per-user permissions
protect it; BitLocker is recommended for full-disk protection.

## Files

- Originals are never modified: thumbnails and camera-model reads open files read-only, and
  icloudpd is never asked to write EXIF data.
- Nothing is overwritten: icloudpd keeps existing files; iPhotoVault's own copies use
  no-overwrite renames.
- Nothing is deleted: damaged copies go to `Quarantine\`, changing folders leaves the old
  folder, and uninstall never touches a backup folder. Uninstall keeps iPhotoVault's own data
  (database, sign-ins, saved passwords) unless you answer Yes when it asks.
