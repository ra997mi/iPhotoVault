"""Simulated icloudpd 1.36.2 for automated tests (no network, no Apple account).

Behaviour is driven by a JSON state file named in FAKE_ICLOUDPD_STATE:
{
  "session_valid": true,           # false -> two-factor authentication required
  "auth": "ok" | "2fa" | "badpw" | "no_session" | "network" | "throttled",
  "code": "123456",                # accepted verification code
  "assets": [{"name": "IMG_0001.HEIC", "date": "2025-06-01T10:00:00", "type": "photo",
              "size": 2048, "albums": ["Holiday"], "live": false,
              "hidden": false}],         # hidden: only listed by --album Hidden
  "fail_names": ["IMG_0003.HEIC"], # these downloads fail with a connection error
  "skip": {"IMG_0004.HEIC": "no_original"},  # not saved, with the message in SKIP_LINES
  "write_error": "",  # every file fails with this error text
  "indexing": false,  # Apple is still preparing a new library
  "delay": 0.0,                    # seconds per downloaded file
  "listing_incomplete": false,
  "log": "path",                   # every argv is appended here, one JSON list per line
  "users": {"sara@example.com": {"assets": [...]}}   # another account's own library
}
Message texts are copied from the real icloudpd source.
"""

import json
import os
import sys
import time
from datetime import datetime

HEADERS = {".heic": b"\x00\x00\x00\x18ftypheic", ".jpg": b"\xff\xd8\xff\xe0", ".mov": b"\x00\x00\x00\x14ftypqt  ",
           ".mp4": b"\x00\x00\x00\x18ftypmp42", ".png": b"\x89PNG\r\n\x1a\n", ".dng": b"II*\x00"}


# What icloudpd prints for an item it does not save, although the run ends normally.
# (level, text); level None: printed without the log prefix.
SKIP_LINES = {
    "no_original": ("ERROR", "original size does not exist for {name}. Skipping..."),
    "bad_record": (None, "KeyError: 'resOriginalRes' attribute was not found in the photo fields."),
    "no_master": ("WARNING", "Skipping asset A1B2: its master record C3D4 was not returned"),
    "no_folder": ("ERROR", "Could not create folder {folder}"),
    "io_error": ("ERROR", "IOError while writing file to {path}: [Errno 2] No such file or directory. "
                          "Skipping this file..."),
}


def log(level, msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {level:<8} {msg}", flush=True)


def opt(argv, name, default=None, many=False):
    values = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == name]
    if many:
        return values
    return values[-1] if values else default


def content(name, size, seed):
    ext = os.path.splitext(name)[1].lower()
    head = HEADERS.get(ext, b"DATA")
    body = (seed.encode() * (size // max(1, len(seed)) + 1))
    return (head + body)[:max(size, len(head))]


def target_path(argv, asset):
    date = datetime.fromisoformat(asset["date"])
    structure = opt(argv, "--folder-structure", "{:%Y}/{:%m}/{:%d}")
    sub = "" if structure == "none" else structure.format(date)
    name = asset["name"]
    if opt(argv, "--file-match-policy") == "name-id7":
        stem, ext = os.path.splitext(name)
        name = f"{stem}_{asset.get('id', 'AbCdEfG')[:7]}{ext}"
    base = opt(argv, "--directory")
    if asset["type"] == "video" and opt(argv, "--video-directory"):
        base = opt(argv, "--video-directory")
    paths = [(os.path.normpath(os.path.join(base, sub, name)), asset["size"], name)]
    if asset.get("live") and "--skip-live-photos" not in argv:
        live_base = opt(argv, "--live-photo-directory") or opt(argv, "--directory")
        mov = os.path.splitext(name)[0] + "_HEVC.MOV"
        paths.append((os.path.normpath(os.path.join(live_base, sub, mov)), asset["size"] // 2 + 10, mov))
    return paths


def main(argv):
    if "--version" in argv:
        print("Version:1.36.2, commit sha:fake000, commit timestamp:Sat Dec 12 13:51:45 2026 UTC")
        return 0
    with open(os.environ["FAKE_ICLOUDPD_STATE"], encoding="utf-8") as fh:
        state = json.load(fh)
    if state.get("log"):
        with open(state["log"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps(argv) + "\n")

    user = opt(argv, "--username")
    auth = state.get("auth", "ok")
    if auth == "network":
        log("INFO", "Could not connect to iCloud: Max retries exceeded")
        return 1
    if auth == "throttled":   # pyicloud_ipd throw_on_503: Apple answered HTTP 503
        log("INFO", "Apple iCloud is temporary refusing to serve icloudpd")
        return 1
    if auth == "badpw":
        log("ERROR", "Invalid email/password combination.")
        return 1
    if auth == "no_session" or (not state.get("session_valid", True) and auth == "no_password"):
        log("ERROR", f"Cannot log in as {user}: the saved session is missing or no password was given")
        return 1
    if auth == "2fa" or not state.get("session_valid", True):
        log("INFO", "Two-factor authentication is required (2fa)")
        print("  a: (•••) •••-••12", flush=True)
        try:
            answer = input("Please enter two-factor authentication code or device index (a) to send SMS with a code: ").strip().lower()
            if answer == "a":
                answer = input("Please enter two-factor authentication code that you received over SMS: ").strip()
        except EOFError:
            print("Traceback (most recent call last):\nEOFError: EOF when reading a line", flush=True)
            return 1
        if answer != state.get("code", "123456"):
            log("INFO", "Failed to verify two-factor authentication code")
            return 1
        log("INFO", "Great, you're all set up. The script can now be run without user interaction until 2FA expires.")
        state["session_valid"] = True
        state["auth"] = "ok"
        with open(os.environ["FAKE_ICLOUDPD_STATE"], "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    if "--auth-only" in argv:
        log("INFO", "Authentication completed successfully")
        return 0

    library = state.get("users", {}).get(user, {}).get("assets", state.get("assets", []))
    if "--list-albums" in argv:
        names = sorted({a for asset in library for a in asset.get("albums", [])})
        print("Albums:")
        print(*(["All Photos"] + names), sep="\n")
        return 0

    if state.get("indexing"):
        log("INFO", "Apple iCloud Photo Library (PrimarySync) has not finished indexing yet")
        return 1

    album = opt(argv, "--album")
    # Like iCloud: the whole collection leaves out Hidden items; the "Hidden" smart album
    # lists exactly those.
    if album == "Hidden":
        assets = [a for a in library if a.get("hidden")]
    else:
        assets = [a for a in library if not a.get("hidden")
                  and (not album or album in a.get("albums", []))]
    assets.sort(key=lambda a: a["date"], reverse=True)  # iCloud lists newest first
    only_print = "--only-print-filenames" in argv
    until_found = int(opt(argv, "--until-found", "0") or 0)
    suffix = opt(argv, "--temp-suffix", ".part")
    sizes = ",".join(opt(argv, "--size", many=True) or ["original"])
    if not only_print:
        log("INFO", f"Downloading {len(assets)} {sizes} photos and videos to {opt(argv, '--directory')} ...")
    consecutive = 0
    for asset in assets:
        for path, size, name in target_path(argv, asset):
            if os.path.exists(path) and os.path.getsize(path) == size:
                consecutive += 1
                continue
            consecutive = 0
            if only_print:
                print(path, flush=True)
                continue
            skip = state.get("skip", {}).get(name)
            if skip:
                level, text = SKIP_LINES[skip]
                text = text.format(name=name, path=path, folder=os.path.dirname(path))
                if level:
                    log(level, text)
                else:
                    print(text, flush=True)
                if skip == "io_error":
                    log("ERROR", f"Could not download {name}. Please try again later.")
                continue
            if state.get("write_error"):          # the drive is full or refuses to be written
                log("ERROR", f"IOError while writing file to {path}: {state['write_error']}")
                log("ERROR", f"Could not download {name}. Please try again later.")
                continue
            if name in state.get("fail_names", []):
                # the cause, then always this second line (icloudpd's MAX_RETRIES is 0)
                log("ERROR", f"Could not connect to iCloud to download {path}: ConnectionError")
                log("ERROR", f"Could not download {name}. Please try again later.")
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + suffix
            with open(tmp, "wb") as fh:
                fh.write(content(name, size, asset.get("seed", name)))
            time.sleep(float(state.get("delay", 0)))
            os.replace(tmp, path)
            ts = datetime.fromisoformat(asset["date"]).timestamp()
            os.utime(path, (ts, ts))   # real icloudpd: download.set_utime(path, created_date)
            shown = path if len(path) <= 96 else path[:46] + "..." + path[-46:]
            log("INFO", f"Downloaded {shown}")
        if until_found and consecutive >= until_found:
            break
    if state.get("listing_incomplete") and not until_found and not album:
        # as in 1.36.2: exit code 1, and never on a run that may stop early
        log("ERROR", f"iCloud listed only 1 of {len(assets)} items in the library; the listing ended "
                     "early, so not everything was downloaded. Run icloudpd again to download the rest")
        return 1
    if not only_print:
        log("INFO", "All photos and videos have been downloaded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
