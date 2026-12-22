"""After 7 days without a successful backup, Home, the family table, the tray, --status and one
notification say so, whatever the reason is."""

from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("PySide6")

from app.notifications.notifier import Kind
from app.services.health import overdue
from app.workers.tray_app import tray_status
from tests.test_gui import gctx, window  # noqa: F401
from tests.test_home import home  # noqa: F401
from tests.test_worker import make_worker, tick_until_idle, wctx  # noqa: F401

DAY = 86400


def ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def last_backup_was(ctx, days: float) -> None:
    ctx.db.execute("UPDATE sync_history SET completed_at=?", (ago(days),))


@pytest.mark.parametrize("days,text", [
    (0, ""), (6.9, ""), (7.1, "No successful backup for 7 days"), (30.5, "No successful backup for 30 days"),
    (-3, "")])
def test_after_seven_days(days, text):
    assert overdue(ago(days)) == text


def test_no_backup_and_no_try_is_not_overdue():
    assert overdue(None) == ""


def test_home_says_it(home, gctx):
    win, page = home
    last_backup_was(gctx, 9.5)
    gctx.media.mark_missing(1)                     # any change: the numbers are read again
    gctx.media.forget_missing()
    page.refresh({"status": "idle"})
    assert page.headline.text() == "No successful backup for 9 days"
    page.refresh({"status": "auth_required", "message": "Sign in again."})
    assert page.headline.text() == "iCloud sign-in needed"
    assert page.detail.text() == "Sign in again.\nNo successful backup for 9 days."
    page.refresh({"status": "syncing"})
    assert "No successful" not in page.headline.text() + page.detail.text()


def test_a_first_backup_that_never_succeeds_counts_from_the_first_try(wctx):
    account = wctx.accounts.upsert("me@example.com")
    job = wctx.sync.create_job("full_scan", account)
    wctx.sync.set_status(job, "failed", "x")
    wctx.db.execute("UPDATE sync_jobs SET created_at=?", (ago(8.5),))
    assert overdue(wctx.for_account(account).sync.waiting_since()) == "No successful backup for 8 days"


def backup_ended_at(ctx, at: float) -> None:
    ctx.db.execute("UPDATE sync_history SET completed_at=?",
                   (datetime.fromtimestamp(at, timezone.utc).isoformat(),))


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc).timestamp()

    def __call__(self):
        return self.now


@pytest.fixture
def worker(wctx, fake_cloud):
    """A worker that has made one backup and is paused since."""
    clock = Clock()
    w = make_worker(wctx, fake_cloud, clock=clock)
    tick_until_idle(w)
    w._set_paused(True)
    backup_ended_at(wctx, clock.now)          # the clock stood still while the backup ran
    w.notes.sent.clear()
    return w, clock


def hours(w, clock, n):
    for _ in range(n * 12):
        clock.now += 300
        w.tick()


def told(w):
    return [(t, x) for k, t, x in w.notes.sent if k == Kind.BACKUP_OVERDUE]


def test_the_worker_tells_once(worker):
    w, clock = worker
    hours(w, clock, 24 * 6)
    assert told(w) == []
    hours(w, clock, 24 * 3)
    assert [t for t, _ in told(w)] == ["No successful backup for 7 days"]
    state = {"accounts": w._account_entries(), "paused": True}
    assert tray_status(state) == "Paused. No successful backup for 9 days"


def test_no_alarm_right_after_a_long_sleep(worker):
    """The PC was off for two weeks: first let the backup catch up."""
    w, clock = worker
    hours(w, clock, 2)
    clock.now += 14 * DAY
    w.tick()
    clock.now += 60
    w.tick()
    assert told(w) == []
    hours(w, clock, 2)
    assert len(told(w)) == 1


def test_it_is_told_again_after_a_backup_in_between(worker, wctx):
    w, clock = worker
    hours(w, clock, 24 * 8)
    backup_ended_at(wctx, clock.now)
    hours(w, clock, 2)
    hours(w, clock, 24 * 8)
    assert len(told(w)) == 2


def test_status_says_it(gctx):
    from app.services.app_context import adopt_current_account
    adopt_current_account(gctx)
    last_backup_was(gctx, 9.5)
    from app.main import status
    assert status(gctx)["accounts"][0]["backup_state"] == "No successful backup for 9 days"
