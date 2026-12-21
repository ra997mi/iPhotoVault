"""When Apple refuses (HTTP 503) every further try makes it worse: the wait must survive a
restart, Resume and a change of settings, and no other request may be sent meanwhile."""

import pytest

from app.icloud.output_parser import Ev, parse_line
from app.scheduler.schedule import Scheduler
from app.services.errors import Outcome
from app.services.sync_engine import SyncMode
from app.workers.ipc import WorkerClient
from tests.test_sync_engine import ctx, library, run  # noqa: F401
from tests.test_worker import Clock, make_worker, tick_until_idle, wctx  # noqa: F401

THREE_HOURS = 3 * 3600


@pytest.fixture
def refused(wctx, fake_cloud):
    fake_cloud.set(auth="throttled")
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_idle(w)
    fake_cloud.set(auth="ok")
    return w, clock, len(fake_cloud.calls())


def test_the_wait_survives_a_restart_of_the_worker(wctx, fake_cloud, refused):
    _, clock, calls = refused
    clock.advance(3600)
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_idle(w)
    assert len(fake_cloud.calls()) == calls
    clock.advance(2 * 3600)
    tick_until_idle(w)
    assert len(fake_cloud.calls()) > calls


def test_resume_and_a_shorter_interval_do_not_end_the_wait(wctx, fake_cloud, refused):
    w, clock, calls = refused
    client = WorkerClient(wctx.db)
    client.send("pause")
    client.send("resume")
    wctx.settings_service.update(sync_interval_minutes=15)
    tick_until_idle(w)
    clock.advance(16 * 60)
    tick_until_idle(w)
    assert len(fake_cloud.calls()) == calls


def test_back_up_now_is_the_persons_own_decision(wctx, fake_cloud, refused):
    w, _, calls = refused
    WorkerClient(wctx.db).send("sync_now")
    tick_until_idle(w)
    assert len(fake_cloud.calls()) > calls
    assert WorkerClient(wctx.db).state()["last_result"]["outcome"] == "success"
    assert w.scheduler.seconds_until_due() <= 30 * 60      # it worked: back to normal


def test_a_wrong_clock_cannot_stretch_the_wait(wctx, fake_cloud, refused):
    _, clock, _ = refused
    clock.advance(-30 * 24 * 3600)                         # the clock was a month ahead
    w = make_worker(wctx, fake_cloud, clock=clock)
    assert w.scheduler.seconds_until_due() <= THREE_HOURS


def test_a_new_sign_in_ends_the_wait():
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(SyncMode.FULL, Outcome.ICLOUD_UNAVAILABLE, retry_after_s=THREE_HOURS)
    s.unblock()                                            # Apple has just accepted a sign-in
    assert s.due()


@pytest.mark.parametrize("when", ["list", "first album"])
@pytest.mark.parametrize("mode", [SyncMode.FULL, SyncMode.ALBUMS])
def test_refused_while_reading_albums(ctx, fake_cloud, monkeypatch, mode, when):
    library(fake_cloud)
    run(ctx, fake_cloud)
    from app.services import sync_engine
    name = "list_albums_args" if when == "list" else "album_listing_args"
    real = getattr(sync_engine.commands, name)

    def refuse_from_now_on(*a, **k):
        fake_cloud.set(auth="throttled")
        return real(*a, **k)

    monkeypatch.setattr(sync_engine.commands, name, refuse_from_now_on)
    before = len(fake_cloud.calls())
    res = run(ctx, fake_cloud, mode)
    asked = [c for c in fake_cloud.calls()[before:] if "--list-albums" in c or "--only-print-filenames" in c]
    assert len(asked) == (1 if when == "list" else 2)      # "Family" is not asked for any more
    assert res.retry_after_s == THREE_HOURS
    # the photos are safe either way; only somebody who asked for the albums did not get them
    assert res.outcome == (Outcome.SUCCESS if mode == SyncMode.FULL else Outcome.ICLOUD_UNAVAILABLE)
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(res.mode, res.outcome, retry_after_s=res.retry_after_s)
    clock.advance(2 * 3600)
    assert not s.due()


def test_albums_that_could_not_be_read_are_not_called_complete(ctx, fake_cloud):
    library(fake_cloud)
    run(ctx, fake_cloud)
    fake_cloud.set(auth="badpw")
    res = run(ctx, fake_cloud, SyncMode.ALBUMS)
    assert res.outcome == Outcome.FAILED and "album" in res.message


# ------------------------------------------------ a library Apple is still preparing
def test_library_not_indexed_yet(ctx, fake_cloud):
    assert parse_line("2026-12-22 10:00:00 INFO     Apple iCloud Photo Library (PrimarySync) has not "
                      "finished indexing yet").kind == Ev.INDEXING
    library(fake_cloud)
    fake_cloud.set(indexing=True)
    res = run(ctx, fake_cloud)
    assert res.outcome == Outcome.ICLOUD_UNAVAILABLE
    assert "preparing" in res.message and res.retry_after_s == 30 * 60


@pytest.mark.parametrize("mode,outcome", [(SyncMode.INCREMENTAL, Outcome.OFFLINE),
                                          (SyncMode.VERIFY, Outcome.SUCCESS)])
def test_only_an_answer_from_apple_ends_the_wait(mode, outcome):
    clock = Clock()
    s = Scheduler(clock=clock)
    s.record(SyncMode.FULL, Outcome.ICLOUD_UNAVAILABLE, retry_after_s=THREE_HOURS)
    s.record(mode, outcome)
    clock.advance(2 * 3600)
    assert not s.due()
    s.record(SyncMode.INCREMENTAL, Outcome.SUCCESS)
    assert s.next_run_at - clock() == 30 * 60
