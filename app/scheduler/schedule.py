"""Decides when the next backup runs and which kind.

Wall-clock time is used on purpose: after the PC wakes from sleep, a run that
became due while it slept starts straight away.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.services.errors import RETRYABLE, Outcome
from app.services.sync_engine import SyncMode

FULL_SCAN_EVERY_S = 7 * 24 * 3600          # weekly full pass catches anything missed
MAX_RETRY_DELAY_S = 30 * 60


@dataclass
class Scheduler:
    interval_s: int = 30 * 60
    verify_every_s: int = 7 * 24 * 3600     # 0 = never
    next_run_at: float = 0.0                # 0 = as soon as possible
    last_full_at: float = 0.0
    last_verify_at: float = 0.0
    failures: int = 0
    full_needed: bool = False
    paused: bool = False
    blocked_reason: str = ""                # e.g. auth_required: wait for the user
    retry_base_s: int = 60
    max_retries: int = 5                    # quick retries before falling back to the interval
    refused_until: float = 0.0              # Apple asked to be left alone; only a person ends it
    clock: callable = field(default=time.time, repr=False)

    def configure(self, interval_minutes: int, verify_days: int, retry_base_s: int = 60,
                  max_retries: int = 5) -> None:
        self.retry_base_s = retry_base_s
        self.max_retries = max_retries
        new_interval = interval_minutes * 60
        if new_interval != self.interval_s and self.next_run_at:
            self.next_run_at = max(self.refused_until,
                                   min(self.next_run_at, self.clock() + new_interval))
        self.interval_s = new_interval
        self.verify_every_s = verify_days * 24 * 3600

    def due(self) -> bool:
        return not self.paused and not self.blocked_reason and self.clock() >= self.next_run_at

    def seconds_until_due(self) -> float | None:
        if self.paused or self.blocked_reason:
            return None
        return max(0.0, self.next_run_at - self.clock())

    def next_mode(self) -> SyncMode:
        now = self.clock()
        if self.full_needed or not self.last_full_at or now - self.last_full_at >= FULL_SCAN_EVERY_S:
            return SyncMode.FULL
        if self.verify_every_s and now - self.last_verify_at >= self.verify_every_s:
            return SyncMode.VERIFY
        return SyncMode.INCREMENTAL

    def record(self, mode: SyncMode, outcome: Outcome, *, needs_full_scan: bool = False,
               retry_after_s: int = 0, used_icloud: bool = False) -> None:
        """used_icloud: the run got as far as starting icloudpd, so a repeat costs a sign-in
        and a listing at Apple."""
        if retry_after_s:
            self.refused_until = self.clock() + retry_after_s
        elif outcome in (Outcome.SUCCESS, Outcome.PARTIAL) and mode != SyncMode.VERIFY:
            self.refused_until = 0.0
        self._plan_next(mode, outcome, needs_full_scan, used_icloud)
        self.next_run_at = max(self.next_run_at, self.refused_until)

    def _plan_next(self, mode: SyncMode, outcome: Outcome, needs_full_scan: bool,
                   used_icloud: bool) -> None:
        now = self.clock()
        ok = outcome in (Outcome.SUCCESS, Outcome.PARTIAL)
        if ok and mode in (SyncMode.FULL, SyncMode.RESCAN, SyncMode.RETRY_FAILED) \
                and outcome == Outcome.SUCCESS:
            self.last_full_at = now
            self.full_needed = False
        if ok and (mode in (SyncMode.VERIFY, SyncMode.RESCAN) or not self.last_verify_at):
            self.last_verify_at = now   # the first backup hashes every file, so it counts
        if needs_full_scan or outcome == Outcome.PARTIAL:
            self.full_needed = True   # failed or missing files need a full pass to be fetched

        if outcome in (Outcome.AUTH_REQUIRED, Outcome.AUTH_FAILED):
            self.blocked_reason = "auth_required"
            return
        if outcome == Outcome.NOT_CONFIGURED:
            self.blocked_reason = outcome.value
            return
        if outcome == Outcome.ENGINE_MISSING:    # e.g. held by antivirus: look again later
            self.failures += 1
            self.next_run_at = now + self.interval_s
            return
        if outcome in RETRYABLE and outcome != Outcome.PARTIAL:
            self.failures += 1
            if self.failures > self.max_retries:
                delay = self.interval_s          # stop hammering; try again at the normal interval
            else:
                delay = min(MAX_RETRY_DELAY_S, self.interval_s,
                            self.retry_base_s * 2 ** (self.failures - 1))
            self.next_run_at = now + delay
            return
        if outcome in (Outcome.DESTINATION_UNAVAILABLE, Outcome.DISK_FULL,
                       Outcome.PERMISSION_DENIED):
            self.failures += 1
            # Re-check every minute until the drive is back. A drive that only turned out to be
            # full or read-only during the download would start icloudpd each time.
            self.next_run_at = now + (self.interval_s if used_icloud and
                                      outcome != Outcome.DESTINATION_UNAVAILABLE else 60)
            return
        self.failures = 0
        # Missing/damaged files are fetched again soon; failed downloads wait one interval
        # so a file that keeps failing doesn't cause a full scan every minute - nor does one
        # that arrives damaged again in the full scan meant to replace it.
        again = needs_full_scan and mode not in (SyncMode.FULL, SyncMode.RETRY_FAILED)
        self.next_run_at = now + (60 if again else self.interval_s)

    def unblock(self) -> None:
        self.blocked_reason = ""
        self.refused_until = 0.0         # Apple has just accepted a sign-in
        self.next_run_at = self.clock()

    def run_now(self) -> None:
        self.next_run_at = max(self.clock(), self.refused_until)
