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


def test_a_run_whose_end_could_not_be_written_is_closed(wctx, fake_cloud, monkeypatch):
    """Otherwise it stays "running" until the worker restarts, and Home knows of no problem."""
    real = SyncRepository.set_status

    def locked_at_the_end(self, job_id, status, error=None):
        if status == "completed":
            raise DatabaseLockedError("busy")
        return real(self, job_id, status, error)

    monkeypatch.setattr(SyncRepository, "set_status", locked_at_the_end)
    w = make_worker(wctx, fake_cloud)
    tick_until_idle(w)
    jobs = wctx.sync.jobs()
    assert [j["status"] for j in jobs] == ["failed"] and jobs[0]["error_message"]
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == "failed"
    assert wctx.sync.has_gap()                      # so the next run is a full one


def test_a_slow_online_check_does_not_stop_the_heartbeat(wctx, fake_cloud):
    """Without internet the check can take a minute; after 20 s without a sign of life the
    window says that the background backup is not running."""
    asked, answer = threading.Event(), threading.Event()

    def slow_check():
        asked.set()
        assert answer.wait(5), "tick() waited for the online check"
        return False

    w = make_worker(wctx, fake_cloud, online=slow_check)
    try:
        w.tick()                    # comes back although the check still waits for its answer
        assert asked.wait(10)
        w.tick()
        assert WorkerClient(wctx.db).state()["status"] != "syncing"     # nothing is backed up yet
    finally:
        answer.set()
    tick_until_idle(w)
    assert WorkerClient(wctx.db).state()["status"] == "waiting_network"
    assert fake_cloud.calls() == []


def test_back_online_is_said_when_the_backup_starts(wctx, fake_cloud):
    online = {"v": False}
    clock = Clock()
    w = make_worker(wctx, fake_cloud, online=lambda: online["v"], clock=clock)
    tick_until_idle(w)
    online["v"] = True
    fake_cloud.set(delay=0.3)
    clock.advance(120)
    w.tick()
    for _ in range(200):
        w.tick()
        if len(w.notes.sent) > 1:
            break
        w._thread and w._thread.join(0.05)
    assert [title for _, title, _ in w.notes.sent][:2] == ["Internet connection lost", "Backup resumed"]
    assert w.busy                                   # said at the start, not after the backup
    tick_until_idle(w)
