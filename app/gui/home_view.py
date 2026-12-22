"""What Home says for a given state: plain functions, no widgets and no database."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.gui.widgets import human_bytes, human_time
from app.services.health import overdue, with_overdue
from app.services.library_numbers import LibraryNumbers

STATUS_TEXT = {
    "syncing": ("busy", "Backing up"),
    "paused": ("warn", "Paused"),
    "auth_required": ("bad", "iCloud sign-in needed"),
    "waiting_network": ("warn", "Waiting for internet"),
    "waiting_destination": ("bad", "Backup drive not available"),
    "not_configured": ("warn", "Set up iPhotoVault"),
    "error": ("bad", "Last backup had a problem"),
    "stopped": ("idle", "Background backup is not running"),
}
PHASE_TEXT = {"verifying": "Verifying downloaded files", "albums": "Reading album information"}
# status -> (button text, what it does)
ACTIONS = {"auth_required": ("Sign in", "account"), "not_configured": ("Set up", "_setup"),
           "waiting_destination": ("Choose folder", "account"),
           "stopped": ("Start background backup", "_start_worker"),
           "syncing": ("Pause", "pause")}
SIGN_IN_TEXT = {"authenticated": "Signed in", "expired": "Expired", "failed": "Failed",
                "needs_mfa": "Code needed", "authenticating": "Signing in…"}


@dataclass(frozen=True)
class HomeFacts:
    """Everything the texts depend on."""
    state: dict                      # what the worker published
    alive: bool                      # the worker runs
    account_id: int | None
    apple_id: str
    backup_folder: str
    auto_sync: bool                  # Settings > Back up automatically (all accounts)
    interval_minutes: int
    account: dict                    # the account's row; {} before setup
    numbers: LibraryNumbers


@dataclass(frozen=True)
class HomeView:
    kind: str                        # good, warn, bad, busy, idle
    headline: str
    detail: str
    can_forget: bool
    action: str                      # "sync", a worker command, a page or "_..." (see _main_action)
    action_text: str
    can_retry: bool                  # there is something to retry
    can_start: bool                  # a backup can be started now
    cards: dict[str, tuple[str, str]] = field(default_factory=dict)


def account_status(entry: dict, numbers: LibraryNumbers) -> str:
    """One account's line in the family table."""
    status = entry.get("status")
    if entry.get("queued") and status != "syncing":
        return "Waiting for its turn"
    if status == "idle":
        return with_overdue(numbers.health, overdue(numbers.waiting_since)).text
    return STATUS_TEXT.get(status, ("", status or ""))[1]


def home_view(f: HomeFacts) -> HomeView:
    # The account shown: its own status, progress and result when the worker lists it.
    entries = f.state.get("accounts") or []
    mine = next((e for e in entries if e.get("id") == f.account_id), None)
    own = mine or f.state
    status = own.get("status", "stopped") if f.alive else "stopped"
    if not f.apple_id or not f.backup_folder:
        status = "not_configured"
    progress = f.state.get("progress") or {}
    if progress.get("account_id") not in (None, f.account_id):
        progress = {}                    # another account is backing up
    next_run = (mine if mine and "next_run_at" in mine else f.state).get("next_run_at")
    failed = ((own.get("last_result") or {}).get("failed", 0) + f.numbers.health.missing)

    kind, headline, detail = _headline(f, status, own, progress, next_run)
    if mine and mine.get("queued") and status != "syncing" and f.alive:
        running = next((e for e in entries if e.get("status") == "syncing"
                        and e.get("id") != f.account_id), None)
        if running:
            kind = "busy"
            headline = f"Waiting for {running.get('name') or running.get('apple_id')}'s backup to finish"
            detail = "Backups run one at a time. This one starts next."

    text, action = ACTIONS.get(status, ("Back up now", "sync"))
    paused = f.state.get("paused", False) or status == "paused"
    if paused and status not in ("stopped", "not_configured"):
        text, action = "Resume", "resume"
    return HomeView(
        kind, headline, detail,
        # not while a full scan that may still bring the files back is waiting to run
        can_forget=status == "idle" and kind != "busy" and f.numbers.health.can_forget
        and f.account_id not in (f.state.get("full_needed") or []),
        action=action, action_text=text, can_retry=failed > 0,
        can_start=f.alive and status != "syncing",
        cards=_cards(f, status, progress, next_run, failed))


def _headline(f: HomeFacts, status: str, own: dict, progress: dict,
              next_run: str | None) -> tuple[str, str, str]:
    kind, text = STATUS_TEXT.get(status, ("idle", status))
    detail = own.get("message", "")
    late = overdue(f.numbers.waiting_since)
    if status == "syncing":
        text = PHASE_TEXT.get(progress.get("phase", ""), text)
        detail = f"{progress.get('downloaded', 0):,} file(s) downloaded this run"
        if progress.get("current"):
            detail += f" · {progress['current']}"
    elif status == "idle":
        health = with_overdue(f.numbers.health, late)
        kind, text = health.kind, health.text
        when = human_time(f.numbers.last_backup) if f.numbers.last_backup else "not yet"
        detail = f"Last backup {when} · {_plan(f, next_run)}"
        if health.hint:
            detail = f"{health.hint}\n{detail}"
    elif status == "stopped":
        detail = ("Backups only run while the background worker is running. It starts automatically "
                  "when you sign in to Windows.")
    if late and status not in ("syncing", "not_configured") and text != late:
        detail = f"{detail}\n{late}.".lstrip("\n")
    return kind, text, detail


def _automatic(f: HomeFacts) -> bool:
    """Two switches: Settings > Back up automatically (all accounts) and the account's own
    "Include in automatic backups"."""
    return f.auto_sync and bool(f.account.get("enabled"))


def _plan(f: HomeFacts, next_run: str | None) -> str:
    # next_run is the worker's next run over the included accounts only, so it says nothing
    # about an account that is left out.
    if not f.auto_sync:
        return "automatic backups are off (Settings)"
    if not _automatic(f):
        return ("this account is not in automatic backups (turn on "
                "“Include in automatic backups” on the Account page)")
    return f"next {human_time(next_run)}" if next_run else "next after the backup that is running now"


def _cards(f: HomeFacts, status: str, progress: dict, next_run: str | None,
           failed: int) -> dict[str, tuple[str, str]]:
    counts, last = f.numbers.by_type, f.numbers.last_backup
    photos = counts.get("photo", 0) + counts.get("raw", 0)
    videos, live = counts.get("video", 0), counts.get("live_photo_video", 0)
    sign_in = f.account.get("auth_status", "signed_out")
    signed_in_at = f.account.get("last_authenticated")
    connection = {"waiting_network": "Offline", "auth_required": "Sign-in needed"}.get(
        status, "Connected" if sign_in == "authenticated" else "Not connected")
    expected = progress.get("expected") or f.state.get("icloud_items")
    pending = (f"≈ {max(0, int(expected) - photos - videos):,}", f"of {int(expected):,} items in iCloud") \
        if expected else ("—", "known during a full scan")
    auto = _automatic(f)
    planned = next_run and auto and status not in ("paused", "auth_required")
    speed = progress.get("speed_bps", 0) if status == "syncing" else 0
    return {
        "icloud": (connection, f.apple_id or "No Apple ID set"),
        "auth": (SIGN_IN_TEXT.get(sign_in, "Signed out"), human_time(signed_in_at) if signed_in_at else ""),
        "photos": (f"{photos:,}", f"{counts.get('raw', 0):,} RAW"),
        "videos": (f"{videos:,}", f"+ {live:,} Live Photo videos"),
        "total": (f"{sum(counts.values()):,}", "verified with SHA-256"),
        "pending": pending,
        "failed": (f"{failed:,}", "retried automatically"),
        "used": (human_bytes(f.numbers.bytes_stored), ""),
        "last": (human_time(last) if last else "Never", ""),
        "next": (human_time(next_run) if planned else "—",
                 f"every {f.interval_minutes} min" if auto else
                 "off for this account" if f.auto_sync else "automatic sync off"),
        "speed": (f"{human_bytes(speed)}/s" if speed else "—", "")}
