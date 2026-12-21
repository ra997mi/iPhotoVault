"""Turns icloudpd's console output into structured events.

Message texts are taken from the icloudpd 1.36.2 source (icloudpd/base.py,
icloudpd/authentication.py, icloudpd/download.py, pyicloud_ipd/base.py). If a
future icloudpd rewords them, unrecognised lines are still logged and the run
outcome falls back to the process exit code.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field

LOG_LINE = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(.*)$")


class Ev(str, enum.Enum):
    LOG = "log"                          # anything not recognised
    AUTH_2FA_REQUIRED = "auth_2fa_required"
    AUTH_2SA_REQUIRED = "auth_2sa_required"
    AUTH_SECURITY_KEY = "auth_security_key"
    AUTH_SUCCESS = "auth_success"
    AUTH_FAILED = "auth_failed"          # wrong password, Apple refused
    AUTH_NO_SESSION = "auth_no_session"  # session gone and no password available
    MFA_FAILED = "mfa_failed"
    ADP_WEB_ACCESS_DISABLED = "adp_web_access_disabled"
    ADP_APPROVAL_WAITING = "adp_approval_waiting"
    KEYRING_ERROR = "keyring_error"
    DOWNLOAD_PLAN = "download_plan"      # "Downloading 1234 original photos and videos to ..."
    DOWNLOADED = "downloaded"
    DOWNLOAD_ERROR = "download_error"    # why a file failed; DOWNLOAD_GAVE_UP follows
    DOWNLOAD_GAVE_UP = "download_gave_up"    # the file was not saved
    ITEM_UNAVAILABLE = "item_unavailable"    # iCloud lists the item but cannot deliver it
    UNKNOWN_ERROR = "unknown_error"      # an ERROR line nobody has seen before
    CONNECTION_ERROR = "connection_error"
    SESSION_ERROR = "session_error"
    SERVICE_UNAVAILABLE = "service_unavailable"
    APPLE_REFUSING = "apple_refusing"    # HTTP 503 from Apple: too many sign-ins, try later
    LISTING_INCOMPLETE = "listing_incomplete"
    ALL_DONE = "all_done"
    INDEXING = "indexing"
    DEVICE_OPTION = "device_option"      # "  a: (•••) •••-••12" before the 2FA prompt
    PRINTED_PATH = "printed_path"        # --only-print-filenames output
    DISK_FULL = "disk_full"
    PERMISSION_DENIED = "permission_denied"


class Prompt(str, enum.Enum):
    CODE_OR_DEVICE = "code_or_device"    # 2FA code or letter to send an SMS
    CODE = "code"
    SMS_CODE = "sms_code"
    TWO_STEP_DEVICE = "two_step_device"
    TWO_STEP_CODE = "two_step_code"
    PASSWORD = "password"                # console password prompt: password missing
    SAVE_PASSWORD = "save_password"


@dataclass(frozen=True)
class Event:
    kind: Ev
    message: str
    level: str = "INFO"
    data: dict = field(default_factory=dict)


_RULES: list[tuple[Ev, re.Pattern[str]]] = [
    (Ev.ITEM_UNAVAILABLE, re.compile(r"size does not exist for .*Skipping|"
                                     r"^KeyError: .* attribute was not found in the photo fields|"
                                     r"^Skipping asset .* its master record .* was not returned")),
    # Only the date is odd: the photo itself is saved.
    (Ev.LOG, re.compile(r"^Could not convert photo created date|^Photo created date was not valid")),
    (Ev.DISK_FULL, re.compile(r"No space left on device|not enough space on the disk|Errno 28|WinError 112")),
    (Ev.PERMISSION_DENIED, re.compile(r"Permission denied|Access is denied|WinError 5\b|Errno 13")),
    (Ev.AUTH_2FA_REQUIRED, re.compile(r"Two-factor authentication is required")),
    (Ev.AUTH_2SA_REQUIRED, re.compile(r"Two-step authentication is required")),
    (Ev.AUTH_SECURITY_KEY, re.compile(r"uses security keys instead of codes|Plug in a security key")),
    (Ev.AUTH_SUCCESS, re.compile(r"Authentication completed successfully|Great, you're all set up")),
    (Ev.AUTH_NO_SESSION, re.compile(r"Cannot log in as .*saved session is missing|"
                                    r"None of providers gave password|No stored password")),
    (Ev.AUTH_FAILED, re.compile(r"Invalid email/password combination|Invalid authentication token|"
                                r"Failed to initiate srp authentication")),
    (Ev.MFA_FAILED, re.compile(r"Failed to verify (two-factor|two-step) authentication code|"
                               r"Failed to send (two-factor|two-step) authentication code|"
                               r"Failed to verify the security key")),
    (Ev.ADP_WEB_ACCESS_DISABLED, re.compile(r"Web access to iCloud data is disabled|"
                                            r"Timed out waiting for the iCloud web access approval")),
    (Ev.ADP_APPROVAL_WAITING, re.compile(r"Approve the iCloud web access request")),
    (Ev.KEYRING_ERROR, re.compile(r"Could not read password from keyring")),
    (Ev.DOWNLOAD_PLAN, re.compile(r"^Downloading (?P<count>\d+|\?\?\?) (?P<sizes>\S+) "
                                  r"(?P<what>.+?) to (?P<dir>.+?) \.\.\.$")),
    (Ev.DOWNLOADED, re.compile(r"^Downloaded (?P<path>.+)$")),
    (Ev.SESSION_ERROR, re.compile(r"Session error, re-authenticating")),
    (Ev.CONNECTION_ERROR, re.compile(r"Could not connect to iCloud|Connection lost while downloading|"
                                     r"ConnectionError|Max retries exceeded|Name or service not known|"
                                     r"getaddrinfo failed")),
    # pyicloud_ipd utils.throw_on_503; before SERVICE_UNAVAILABLE, which means something else
    (Ev.APPLE_REFUSING, re.compile(r"temporary refusing to serve")),
    (Ev.SERVICE_UNAVAILABLE, re.compile(r"Service Unavailable|Webservice not available|"
                                        r"service is not activated|ServiceUnavailable")),
    (Ev.LISTING_INCOMPLETE, re.compile(r"iCloud listed only \d+ of \d+ items")),
    (Ev.ALL_DONE, re.compile(r"All (photos and videos|photos|videos|photo or video)"
                             r"( that iCloud listed)? have been downloaded")),
    (Ev.INDEXING, re.compile(r"still indexing|has not finished indexing|"
                             r"not finished indexing")),
    (Ev.DOWNLOAD_GAVE_UP, re.compile(r"^Could not download .* Please try again later|"
                                     r"^Could not create folder ")),
    (Ev.DOWNLOAD_ERROR, re.compile(r"^Could not (download|process) |Unable to download|"
                                   r"Error downloading|^Could not find URL to download |"
                                   r"^IOError while writing file|^Got .* will be retried on the next run|"
                                   r" bytes, but iCloud says it has ")),
]

_PROMPTS: list[tuple[Prompt, re.Pattern[str]]] = [
    (Prompt.CODE_OR_DEVICE, re.compile(r"Please enter two-factor authentication code or device index.*:\s*$")),
    (Prompt.SMS_CODE, re.compile(r"Please enter two-factor authentication code that you received over SMS:\s*$")),
    (Prompt.CODE, re.compile(r"Please enter two-factor authentication code:\s*$")),
    (Prompt.TWO_STEP_DEVICE, re.compile(r"Please choose an option:.*:\s*$")),
    (Prompt.TWO_STEP_CODE, re.compile(r"Please enter two-step authentication code:\s*$")),
    (Prompt.PASSWORD, re.compile(r"(iCloud Password for|Enter iCloud password for) .*:\s*$")),
    (Prompt.SAVE_PASSWORD, re.compile(r"Save password in keyring\?.*$")),
]

_DEVICE_OPTION = re.compile(r"^\s{2}(?P<key>[a-z0-9]): (?P<label>.+)$")


def parse_line(line: str) -> Event:
    raw = line.rstrip("\r\n")
    m = LOG_LINE.match(raw)
    level, message = (m.group(1), m.group(2)) if m else ("INFO", raw)
    for kind, rx in _RULES:
        hit = rx.search(message)
        if hit:
            return Event(kind, message, level, hit.groupdict())
    if not m:
        d = _DEVICE_OPTION.match(raw)
        if d:
            return Event(Ev.DEVICE_OPTION, raw, level, d.groupdict())
        if raw and (raw[1:3] == ":\\" or raw.startswith(("/", "\\\\"))):
            return Event(Ev.PRINTED_PATH, raw, level, {"path": raw})
    if level in ("ERROR", "CRITICAL") and m:
        return Event(Ev.UNKNOWN_ERROR, message, level)
    return Event(Ev.LOG, message, level)


def detect_prompt(partial: str) -> Prompt | None:
    """Prompts are printed without a newline, so the reader checks the unfinished line."""
    text = partial.rstrip("\r\n")
    for kind, rx in _PROMPTS:
        if rx.search(text):
            return kind
    return None
