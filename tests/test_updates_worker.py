"""The updater inside the background worker: commands, holding backups, exiting for Setup,
tray text and the notice setting."""
import time
from types import SimpleNamespace

from app.notifications.notifier import FilteredNotifier, Kind, LogNotifier
from app.workers.ipc import COMMANDS, WorkerClient
from app.workers.worker import WorkerService
from tests.test_worker import Clock, wctx  # noqa: F401


class FakeAgent:
    def __init__(self, hold=False, stop=False):
        self.hold, self.stop, self.exit_requested = hold, stop, False
        self.calls, self.ticks, self.cleaned = [], [], 0

    def tick(self, backup_running):
        self.ticks.append(backup_running)

    def holds_backups(self):
        return self.hold

    def wants_backup_stopped(self):
        stop, self.stop = self.stop, False
        return stop

    def check_now(self):
        self.calls.append(("check",))

    def request_install(self, version, stop_backup):
        self.calls.append(("install", version, stop_backup))
        return "ok"

    def cancel(self):
        self.calls.append(("cancel",))

    def cleanup_leftovers(self):
        self.cleaned += 1

    def rebind(self, ctx, channel):
        pass


def worker(ctx, fake_cloud, agent, clock=None):
    return WorkerService(ctx, notifier=LogNotifier(), engine=fake_cloud.engine,
                         online_check=lambda: True, clock=clock or time.time,
                         startup_delay_s=0, updates=agent)


def test_update_commands_are_known():
    assert {"check_updates", "install_update", "cancel_update"} <= COMMANDS


def test_worker_update_commands_reach_agent(wctx, fake_cloud):
    agent = FakeAgent()
    w = worker(wctx, fake_cloud, agent)
    client = WorkerClient(wctx.db)
    client.send("check_updates")
    client.send("install_update", {"version": "1.2.0", "stop_backup": True})
    client.send("cancel_update")
    w._handle_commands()
    assert agent.calls == [("check",), ("install", "1.2.0", True), ("cancel",)]


def test_worker_holds_backups_during_update(wctx, fake_cloud):
    agent = FakeAgent(hold=True)
    w = worker(wctx, fake_cloud, agent)
    w.tick()
    assert not w.busy and agent.ticks == [False]
    agent.hold = False
    w.tick()
    assert w.busy                                          # the due backup starts now
    w.stop_current(wait=True)


def test_worker_stops_backup_when_asked(wctx, fake_cloud):
    agent = FakeAgent(hold=True)
    w = worker(wctx, fake_cloud, FakeAgent())
    w.tick()
    assert w.busy
    w.updates = agent
    agent.stop = True
    w.tick()
    w._thread.join(30)
    assert not w.busy


def test_worker_shuts_down_after_launching_setup(wctx, fake_cloud):
    agent = FakeAgent(hold=True)
    w = worker(wctx, fake_cloud, agent)
    agent.exit_requested = True
    w.tick()
    assert w.shutdown_requested.is_set()


def test_worker_builds_a_real_agent(wctx, fake_cloud):
    w = WorkerService(wctx, notifier=LogNotifier(), engine=fake_cloud.engine,
                      online_check=lambda: True, startup_delay_s=0)
    assert w.updates.holds_backups() is False


def test_tray_status_while_updating():
    from app.workers.tray_app import tray_status
    state = {"update_pending": {"version": "1.2.0"}, "update_progress": {"stage": "downloading"},
             "accounts": [{"name": "Sara", "status": "idle"}]}
    assert tray_status(state) == "Updating to 1.2.0"


def test_update_notice_follows_notifications_setting():
    shown = []
    target = SimpleNamespace(notify=lambda k, t, m: shown.append(k))
    settings = SimpleNamespace(notifications_enabled=True, notify_problems=False,
                               notify_backup_completed=False, notify_new_media=False)
    n = FilteredNotifier(target, lambda: settings)
    n.notify(Kind.UPDATE_AVAILABLE, "t", "m")
    n.notify(Kind.UPDATE_AVAILABLE, "t", "m")            # not de-duplicated like problems
    assert shown == [Kind.UPDATE_AVAILABLE, Kind.UPDATE_AVAILABLE]
    settings.notifications_enabled = False
    n.notify(Kind.UPDATE_AVAILABLE, "t", "m")
    assert len(shown) == 2


def test_settings_default_check_for_updates(wctx):
    assert wctx.settings.check_for_updates is True
