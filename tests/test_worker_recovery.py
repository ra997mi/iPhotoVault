"""One thing that goes wrong in the worker must not take anything else with it."""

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
