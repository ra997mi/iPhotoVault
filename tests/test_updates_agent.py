"""UpdateAgent, checking half: daily check in the worker, published through worker_state."""
import pytest
import requests

from app.paths import AppPaths
from app.services.app_context import bootstrap
from app.updates.agent import CHECK_INTERVAL_S, UpdateAgent
from app.updates.release import RELEASES_API
from app.workers.ipc import WorkerChannel, WorkerClient

PREFIX = "https://github.com/ra997mi/iPhotoVault/releases/download/"


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Resp:
    def __init__(self, status=200, data=None, text=None):
        self.status_code = status
        self._data = data
        self._text = text

    def json(self):
        if self._text is not None:
            raise ValueError("not JSON")
        return self._data


def payload(version="1.2.0"):
    tag = "v" + version
    names = (f"iPhotoVault-Setup-{version}.exe", "SHA256SUMS.txt", "SHA256SUMS.txt.sig")
    return {"tag_name": tag, "draft": False, "prerelease": False,
            "body": "What's new", "html_url": f"https://github.com/ra997mi/iPhotoVault/releases/tag/{tag}",
            "assets": [{"name": n, "browser_download_url": f"{PREFIX}{tag}/{n}"} for n in names]}


class FakeGet:
    """Answers each call with the next item of `answers` (the last one repeats)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append(url)
        answer = self.answers[0] if len(self.answers) == 1 else self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def uctx(tmp_path, memory_store):
    c = bootstrap(AppPaths(tmp_path / "pvdata"), credentials=memory_store, console_logging=False)
    yield c
    c.close()


def make_agent(ctx, get, clock, kind="installed", current="1.0.0"):
    notes = []
    agent = UpdateAgent(ctx, WorkerChannel(ctx.db), lambda t, m: notes.append((t, m)),
                        clock=clock, get=get, kind=kind, current=current, keys=(),
                        launch=lambda argv: None)
    return agent, notes


def run_checks(agent):
    """One tick (starts a due check), wait for the check thread, one tick (publishes)."""
    agent.tick(False)
    t = agent._check_thread
    if t is not None:
        t.join(10)
        assert not t.is_alive()
    agent.tick(False)


def state(ctx):
    return WorkerClient(ctx.db).state()


def test_check_publishes_available_and_notifies_once(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.2.0")))
    agent, notes = make_agent(uctx, get, clock)
    run_checks(agent)
    s = state(uctx)
    assert get.calls == [RELEASES_API]
    offer = s["update_available"]
    assert offer["version"] == "1.2.0" and offer["notes"] == "What's new"
    assert offer["page_url"].endswith("/tag/v1.2.0") and offer["installable"] is True
    assert offer["setup_name"] == "iPhotoVault-Setup-1.2.0.exe"
    assert offer["setup_url"].startswith(PREFIX) and offer["sums_url"].endswith("SHA256SUMS.txt")
    assert offer["sig_url"].endswith("SHA256SUMS.txt.sig")
    assert s["update_check_error"] is None and s["update_checked_at"]
    assert notes == [("iPhotoVault 1.2.0 is available",
                      "Open iPhotoVault to see what's new and update.")]
    assert s["update_notified"] == "1.2.0"

    # Next day: same version again -> no second notification.
    clock.advance(CHECK_INTERVAL_S)
    run_checks(agent)
    assert len(get.calls) == 2 and len(notes) == 1

    # A restarted worker does not notify the same version again either.
    clock.advance(CHECK_INTERVAL_S)
    agent2, notes2 = make_agent(uctx, get, clock)
    run_checks(agent2)
    assert len(get.calls) == 3 and notes2 == []

    # A newer version is notified.
    clock.advance(CHECK_INTERVAL_S)
    get.answers = [Resp(data=payload("1.3.0"))]
    run_checks(agent2)
    assert notes2 == [("iPhotoVault 1.3.0 is available",
                       "Open iPhotoVault to see what's new and update.")]
    assert state(uctx)["update_available"]["version"] == "1.3.0"


def test_no_check_when_setting_off_or_source_copy(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.2.0")))
    uctx.settings_service.update(check_for_updates=False)
    agent, notes = make_agent(uctx, get, clock)
    run_checks(agent)
    clock.advance(3 * CHECK_INTERVAL_S)
    run_checks(agent)
    assert get.calls == [] and "update_available" not in state(uctx)
    # A forced check still works with the setting off.
    agent.check_now()
    run_checks(agent)
    assert get.calls == [RELEASES_API]
    assert state(uctx)["update_available"]["version"] == "1.2.0"

    # Running from source: never automatically, even with the setting on.
    uctx.settings_service.update(check_for_updates=True)
    clock.advance(3 * CHECK_INTERVAL_S)
    src, _ = make_agent(uctx, get, clock, kind="source")
    clock.advance(3 * CHECK_INTERVAL_S)
    run_checks(src)
    assert len(get.calls) == 1
    src.check_now()
    run_checks(src)
    assert len(get.calls) == 2
    assert state(uctx)["update_available"]["installable"] is False


def test_check_interval_and_restart_does_not_recheck(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.2.0")))
    agent, _ = make_agent(uctx, get, clock)
    run_checks(agent)
    assert len(get.calls) == 1
    clock.advance(CHECK_INTERVAL_S - 60)
    run_checks(agent)
    assert len(get.calls) == 1
    # Restart within the 24 h: the stored check time is honoured.
    agent2, _ = make_agent(uctx, get, clock)
    run_checks(agent2)
    assert len(get.calls) == 1
    clock.advance(60)
    run_checks(agent2)
    assert len(get.calls) == 2


def test_check_due_when_last_check_in_future(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.2.0")))
    agent, _ = make_agent(uctx, get, clock)
    run_checks(agent)
    assert len(get.calls) == 1
    clock.advance(-3 * 24 * 3600)          # the PC clock went back three days
    agent2, _ = make_agent(uctx, get, clock)
    run_checks(agent2)
    assert len(get.calls) == 2
    # ...and after that check the normal interval applies again.
    run_checks(agent2)
    assert len(get.calls) == 2


@pytest.mark.parametrize("answer", [
    Resp(status=403, data={"message": "API rate limit exceeded"}),
    Resp(status=503),
    Resp(text="<html>Hotel Wi-Fi login</html>"),
    requests.Timeout("timed out"),
    requests.ConnectionError("offline"),
    Resp(data=["not", "a", "dict"]),
])
def test_check_survives_bad_answers(uctx, answer):
    clock = Clock()
    agent, notes = make_agent(uctx, FakeGet(Resp(data=payload("1.2.0"))), clock)
    run_checks(agent)
    before = state(uctx)["update_available"]
    assert before["version"] == "1.2.0" and len(notes) == 1

    clock.advance(CHECK_INTERVAL_S)
    bad = FakeGet(answer)
    agent2, notes2 = make_agent(uctx, bad, clock)
    run_checks(agent2)                       # no exception escapes
    s = state(uctx)
    assert len(bad.calls) == 1
    assert isinstance(s["update_check_error"], str) and s["update_check_error"]
    assert s["update_available"] == before
    assert notes2 == []
    # It does not hammer GitHub every tick after a failure...
    for _ in range(5):
        run_checks(agent2)
    assert len(bad.calls) == 1 and notes2 == []
    # ...but tries again later, and a good answer clears the error.
    bad.answers = [Resp(data=payload("1.2.0"))]
    clock.advance(CHECK_INTERVAL_S)
    run_checks(agent2)
    assert len(bad.calls) == 2 and state(uctx)["update_check_error"] is None
    assert notes2 == []


def test_portable_copy_offers_download_only(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.2.0")))
    agent, notes = make_agent(uctx, get, clock, kind="portable")
    run_checks(agent)                        # portable copies check automatically too
    offer = state(uctx)["update_available"]
    assert offer["version"] == "1.2.0" and offer["installable"] is False
    assert offer["page_url"] and len(notes) == 1


def test_newer_install_clears_stale_offer(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.1.0")))
    agent, _ = make_agent(uctx, get, clock)
    run_checks(agent)
    assert state(uctx)["update_available"]["version"] == "1.1.0"
    # The user installed 1.1.0; the worker starts again within the 24 h.
    clock.advance(3600)
    agent2, _ = make_agent(uctx, get, clock, current="1.1.0")
    agent2.tick(False)
    assert state(uctx)["update_available"] is None
    assert agent2._check_thread is None      # no check needed for that


def test_no_newer_release_publishes_none(uctx):
    clock, get = Clock(), FakeGet(Resp(data=payload("1.0.0")))
    agent, notes = make_agent(uctx, get, clock)
    run_checks(agent)
    s = state(uctx)
    assert s["update_available"] is None and s["update_check_error"] is None
    assert s["update_checked_at"] and notes == []


def test_only_one_check_at_a_time(uctx):
    import threading
    gate = threading.Event()
    calls = []

    def slow_get(url, **kwargs):
        calls.append(url)
        gate.wait(10)
        return Resp(data=payload("1.2.0"))

    clock = Clock()
    agent, _ = make_agent(uctx, slow_get, clock)
    agent.tick(False)
    agent.check_now()
    agent.tick(False)
    clock.advance(2 * CHECK_INTERVAL_S)
    agent.tick(False)
    gate.set()
    agent._check_thread.join(10)
    agent.tick(False)
    assert len(calls) == 1
    assert state(uctx)["update_available"]["version"] == "1.2.0"


def test_setting_defaults_on(uctx):
    assert uctx.settings.check_for_updates is True
