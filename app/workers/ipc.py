"""GUI <-> worker communication through the shared SQLite database.

No network port and no named pipe to secure: the GUI inserts rows into
worker_commands, the worker takes them, and the worker publishes its state in
worker_state. Both live in the user's own profile folder.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.database.connection import Database, utc_now

COMMANDS = {"sync_now", "full_scan", "retry_failed", "rescan", "verify", "albums",
            "pause", "resume", "stop", "restart", "reload_settings", "accounts_changed",
            "auth_changed", "shutdown", "check_updates", "install_update",
            "cancel_update"}
HEARTBEAT_STALE_S = 20


class WorkerClient:
    """Used by the GUI and CLI."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def send(self, command: str, payload: dict | None = None) -> int:
        if command not in COMMANDS:
            raise ValueError(f"Unknown worker command {command}")
        with self.db.transaction() as c:
            cur = c.execute("INSERT INTO worker_commands(command, payload, created_at) VALUES (?,?,?)",
                            (command, json.dumps(payload) if payload else None, utc_now()))
            return int(cur.lastrowid)

    def state(self) -> dict[str, Any]:
        out = {}
        for r in self.db.query_all("SELECT key, value, updated_at FROM worker_state"):
            try:
                out[r["key"]] = json.loads(r["value"])
            except json.JSONDecodeError:
                pass
        return out

    def is_alive(self) -> bool:
        state = self.state()
        beat = state.get("heartbeat")
        if not beat or state.get("status") == "stopped":   # its last words are fresh too
            return False
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(beat["at"])).total_seconds()
        except (KeyError, ValueError):
            return False
        return age < HEARTBEAT_STALE_S

    def pending(self) -> int:
        return self.db.query_one("SELECT COUNT(*) FROM worker_commands WHERE taken_at IS NULL")[0]


class WorkerChannel:
    """Used by the worker."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def take_commands(self) -> list[tuple[int, str, dict]]:
        # Asked every second: an idle worker only reads.
        if self.db.query_one("SELECT 1 FROM worker_commands WHERE taken_at IS NULL LIMIT 1") is None:
            return []
        with self.db.transaction() as c:
            rows = c.execute("SELECT id, command, payload FROM worker_commands WHERE taken_at IS NULL "
                             "ORDER BY id").fetchall()
            now = utc_now()
            c.executemany("UPDATE worker_commands SET taken_at=? WHERE id=?",
                          [(now, r["id"]) for r in rows])
            # keep the table small
            c.execute("DELETE FROM worker_commands WHERE done_at IS NOT NULL AND id < "
                      "(SELECT COALESCE(MAX(id), 0) - 500 FROM worker_commands)")
        return [(r["id"], r["command"], json.loads(r["payload"]) if r["payload"] else {})
                for r in rows]

    def drop_old(self, command: str, before: str) -> None:
        """Forget requests meant for a worker that is gone (e.g. "shutdown")."""
        with self.db.transaction() as c:
            c.execute("UPDATE worker_commands SET taken_at=?, done_at=?, result='too late' "
                      "WHERE taken_at IS NULL AND command=? AND created_at < ?",
                      (utc_now(), utc_now(), command, before))

    def complete(self, command_id: int, result: str = "ok") -> None:
        with self.db.transaction() as c:
            c.execute("UPDATE worker_commands SET done_at=?, result=? WHERE id=?",
                      (utc_now(), result, command_id))

    def publish(self, **values: Any) -> None:
        now = utc_now()
        with self.db.transaction() as c:
            c.executemany(
                "INSERT INTO worker_state(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                [(k, json.dumps(v), now) for k, v in values.items()])
