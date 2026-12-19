"""Sync outcomes and the plain-language messages shown to users."""

from __future__ import annotations

import enum


class Outcome(str, enum.Enum):
    SUCCESS = "success"
    PARTIAL = "partial"                  # finished, but some files failed (retried next time)
    AUTH_REQUIRED = "auth_required"      # sign-in expired, user must enter a code
    AUTH_FAILED = "auth_failed"
    NOT_CONFIGURED = "not_configured"
    OFFLINE = "offline"
    ICLOUD_UNAVAILABLE = "icloud_unavailable"
    DESTINATION_UNAVAILABLE = "destination_unavailable"
    DISK_FULL = "disk_full"
    PERMISSION_DENIED = "permission_denied"
    CANCELLED = "cancelled"
    BUSY = "busy"
    ENGINE_MISSING = "engine_missing"
    STALLED = "stalled"
    FAILED = "failed"


MESSAGES = {
    Outcome.SUCCESS: "Backup complete.",
    Outcome.PARTIAL: "Backup finished, but some files could not be downloaded. They will be tried again automatically.",
    Outcome.AUTH_REQUIRED: "Your iCloud sign-in has expired. Open iPhotoVault and sign in again to continue backing up.",
    Outcome.AUTH_FAILED: "iCloud did not accept the sign-in. Open iPhotoVault and sign in again.",
    Outcome.NOT_CONFIGURED: "Choose your Apple ID and a backup folder to start.",
    Outcome.OFFLINE: "No internet connection. iPhotoVault will try again when you are back online.",
    Outcome.ICLOUD_UNAVAILABLE: "iCloud Photos is not responding right now. iPhotoVault will try again later.",
    Outcome.DESTINATION_UNAVAILABLE: "The backup folder is not available. Reconnect the drive or choose another folder.",
    Outcome.DISK_FULL: "The backup drive is full. Free up space or choose a bigger drive.",
    Outcome.PERMISSION_DENIED: "iPhotoVault is not allowed to write to the backup folder. Choose another folder.",
    Outcome.CANCELLED: "Backup stopped.",
    Outcome.BUSY: "Another backup or sign-in is already running.",
    Outcome.ENGINE_MISSING: "The download engine is missing. Reinstall iPhotoVault.",
    Outcome.STALLED: "The download stopped responding and was restarted. It will continue next time.",
    Outcome.FAILED: "The backup did not finish. Details are in Logs.",
}

RETRYABLE = {Outcome.PARTIAL, Outcome.OFFLINE, Outcome.ICLOUD_UNAVAILABLE, Outcome.STALLED,
             Outcome.FAILED, Outcome.BUSY}
