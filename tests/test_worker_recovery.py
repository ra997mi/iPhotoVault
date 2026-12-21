"""One thing that goes wrong in the worker must not take anything else with it."""

import threading

from app.database.connection import DatabaseLockedError
from app.database.repositories import SyncRepository
from app.workers.ipc import WorkerClient
from tests.test_worker import Clock, make_worker, tick_until_idle, wctx  # noqa: F401


def test_a_command_that_fails_does_not_lose_the_next_ones(wctx, fake_cloud, monkeypatch):
    w = make_worker(wctx, fake_cloud)
    client = WorkerClient(wctx.db)

    def broken(payload, mode, *, retry=False):
        raise DatabaseLockedError("busy")

    monkeypatch.setattr(w, "_request", broken)
    first, second = client.send("sync_now"), client.send("pause")
    w.tick()
    results = {r["id"]: r["result"] for r in wctx.db.query_all("SELECT id, result FROM worker_commands")}
    assert results == {first: "failed", second: "ok"}
    assert client.state()["paused"] is True and w.scheduler.paused


def test_a_result_that_cannot_be_noted_does_not_lose_the_next_command(wctx, fake_cloud, monkeypatch):
    w = make_worker(wctx, fake_cloud)
    client = WorkerClient(wctx.db)

    def locked(command_id, result="ok"):
        raise DatabaseLockedError("busy")

    monkeypatch.setattr(w.channel, "complete", locked)
    client.send("reload_settings")
    client.send("pause")
    w.tick()
    assert w.scheduler.paused
