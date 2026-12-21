"""UpdateAgent, installing half: on the user's request the worker downloads, proves and
starts the Setup; nothing unproven is ever started."""
import base64
import hashlib
import threading

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.updates.agent import UpdateAgent
from app.workers.ipc import WorkerChannel, WorkerClient
from app.updates.release import RELEASES_API
from tests.test_updates_agent import Clock, Resp, payload, uctx  # noqa: F401

SETUP = "iPhotoVault-Setup-1.2.0.exe"
SETUP_BYTES = b"MZ fake setup " * 1000


def keypair():
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return key, base64.b64encode(pub).decode()


class Body:
    """A streamed download answer (what `download` reads)."""

    def __init__(self, data: bytes, status=200, fail_after: int | None = None, gate=None):
        self.status_code = status
        self.data = data
        self.headers = {"Content-Length": str(len(data))}
        self.fail_after = fail_after
        self.gate = gate

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self.data), 1000):
            if self.gate is not None:
                self.gate.wait(10)
            if self.fail_after is not None and i >= self.fail_after:
                raise OSError("network gone")
            yield self.data[i:i + 1000]

    def close(self):
        pass


class Release:
    """Serves the signed release assets by URL."""

    def __init__(self, key, setup=SETUP_BYTES, sums_name=SETUP, sums_hash=None, sig=None):
        sums = f"{sums_hash or hashlib.sha256(setup).hexdigest()}  {sums_name}\n".encode()
        self.files = {"SHA256SUMS.txt": sums,
                      "SHA256SUMS.txt.sig": sig if sig is not None else base64.b64encode(key.sign(sums)),
                      SETUP: setup}
        self.calls = []
        self.setup_answer = None   # override the Setup's answer (Body with failure or gate)

    def __call__(self, url, **kwargs):
        if url == RELEASES_API:                 # the daily check runs alongside
            return Resp(data=payload("1.2.0"))
        self.calls.append(url)
        name = url.rsplit("/", 1)[1]
        if name == SETUP and self.setup_answer is not None:
            return self.setup_answer
        return Body(self.files[name])


def offer_state(ctx, installable=True):
    from app.updates.release import latest_release
    from dataclasses import asdict
    rel = latest_release(payload("1.2.0"), "1.0.0")
    WorkerChannel(ctx.db).publish(update_available={**asdict(rel), "installable": installable})


def make(ctx, get, keys, launched, notes=None, current="1.0.0"):
    notes = notes if notes is not None else []
    return UpdateAgent(ctx, WorkerChannel(ctx.db), lambda t, m: notes.append((t, m)),
                       clock=Clock(), get=get, kind="installed", current=current, keys=keys,
                       launch=launched.append)


def run(agent, backup_running=False, ticks=60):
    """Tick until the install thread is done and its result handled."""
    for _ in range(ticks):
        agent.tick(backup_running)
        t = agent._install_thread
        if t is not None:
            t.join(10)
        if agent._install_thread is None or not agent._install_thread.is_alive():
            agent.tick(backup_running)
            if agent.exit_requested or agent._pending is None:
                return


def updates_dir(ctx):
    return ctx.paths.root / "Temp" / "Updates"


def state(ctx):
    return WorkerClient(ctx.db).state()


def test_install_when_idle_launches_verified_setup(uctx):
    key, pub = keypair()
    offer_state(uctx)
    launched = []
    agent = make(uctx, Release(key), (pub,), launched)
    assert agent.request_install("1.2.0", stop_backup=False) == "ok"
    assert state(uctx)["update_pending"] == {"version": "1.2.0", "stop_backup": False}
    run(agent)
    setup = updates_dir(uctx) / SETUP
    assert launched == [[str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"]]
    assert setup.read_bytes() == SETUP_BYTES
    assert agent.exit_requested
    assert state(uctx)["update_progress"]["stage"] == "installing"


def test_install_waits_for_backup_and_holds_new_ones(uctx):
    key, pub = keypair()
    offer_state(uctx)
    launched, get = [], Release(key)
    agent = make(uctx, get, (pub,), launched)
    agent.request_install("1.2.0", stop_backup=False)
    for _ in range(3):
        agent.tick(True)
    assert agent.holds_backups() and get.calls == [] and launched == []
    assert state(uctx)["update_progress"]["stage"] == "waiting"
    assert not agent.wants_backup_stopped()
    run(agent, backup_running=False)
    assert len(launched) == 1


def test_stop_backup_choice(uctx):
    key, pub = keypair()
    offer_state(uctx)
    agent = make(uctx, Release(key), (pub,), [])
    agent.request_install("1.2.0", stop_backup=True)
    assert agent.wants_backup_stopped() is True
    assert agent.wants_backup_stopped() is False          # asked once


@pytest.mark.parametrize("case", ["bad_signature", "other_key", "wrong_hash", "wrong_name"])
def test_bad_signature_or_hash_never_launches(uctx, case):
    key, pub = keypair()
    other, _ = keypair()
    rel = {"bad_signature": lambda: Release(key, sig=b"AAAA"),
           "other_key": lambda: Release(other),
           "wrong_hash": lambda: Release(key, sums_hash="0" * 64),
           "wrong_name": lambda: Release(key, sums_name="iPhotoVault-Setup-1.1.0.exe")}[case]()
    offer_state(uctx)
    launched, notes = [], []
    agent = make(uctx, rel, (pub,), launched, notes)
    agent.request_install("1.2.0", stop_backup=False)
    run(agent)
    s = state(uctx)
    assert launched == [] and not agent.exit_requested
    assert s["update_pending"] is None and s["update_progress"] is None and s["update_error"]
    assert not any(updates_dir(uctx).glob("*"))
    assert notes and notes[-1][0] == "Update not installed"
    assert not agent.holds_backups()


def test_failed_download_cleans_up_and_never_launches(uctx):
    key, pub = keypair()
    offer_state(uctx)
    rel = Release(key)
    rel.setup_answer = Body(SETUP_BYTES, fail_after=3000)
    launched = []
    agent = make(uctx, rel, (pub,), launched)
    agent.request_install("1.2.0", stop_backup=False)
    run(agent)
    assert launched == [] and state(uctx)["update_error"] == "The download was interrupted"
    assert not any(updates_dir(uctx).glob("*"))


def test_cancel_while_waiting_and_while_downloading(uctx):
    key, pub = keypair()
    offer_state(uctx)
    launched, notes = [], []
    agent = make(uctx, Release(key), (pub,), launched, notes)
    agent.request_install("1.2.0", stop_backup=False)
    agent.tick(True)                                       # waiting for a backup
    agent.cancel()
    assert not agent.holds_backups() and state(uctx)["update_pending"] is None

    gate = threading.Event()
    rel = Release(key)
    rel.setup_answer = Body(SETUP_BYTES, gate=gate)
    agent = make(uctx, rel, (pub,), launched, notes)
    agent.request_install("1.2.0", stop_backup=False)
    agent.tick(False)                                      # starts the download thread
    agent.cancel()
    gate.set()
    run(agent)
    s = state(uctx)
    assert launched == [] and s["update_pending"] is None and s["update_error"] is None
    assert all(t != "Update not installed" for t, _ in notes)   # a cancel is not a failure
    assert not any(updates_dir(uctx).glob("*"))


def test_pending_update_survives_worker_restart(uctx):
    key, pub = keypair()
    offer_state(uctx)
    first = make(uctx, Release(key), (pub,), [])
    first.request_install("1.2.0", stop_backup=False)
    first.tick(True)                                       # waits for a backup; worker restarts
    launched = []
    again = make(uctx, Release(key), (pub,), launched)
    assert again.holds_backups()
    run(again)
    assert len(launched) == 1


def test_installed_version_clears_pending_on_start(uctx):
    key, pub = keypair()
    offer_state(uctx)
    make(uctx, Release(key), (pub,), []).request_install("1.2.0", stop_backup=False)
    after = make(uctx, Release(key), (pub,), [], current="1.2.0")
    assert not after.holds_backups()
    assert state(uctx)["update_pending"] is None and state(uctx)["update_available"] is None


def test_request_install_without_offer(uctx):
    agent = make(uctx, Release(keypair()[0]), (), [])
    assert agent.request_install("1.2.0", stop_backup=False) == "not_available"
    offer_state(uctx, installable=False)                   # portable copy: download only
    assert agent.request_install("1.2.0", stop_backup=False) == "not_available"
    offer_state(uctx)
    assert agent.request_install("1.3.0", stop_backup=False) == "not_available"
    assert not agent.holds_backups()


def test_no_keys_refuses(uctx):
    key, _ = keypair()
    offer_state(uctx)
    launched = []
    agent = make(uctx, Release(key), (), launched)
    agent.request_install("1.2.0", stop_backup=False)
    run(agent)
    assert launched == [] and state(uctx)["update_error"] == "This copy has no update key"


def test_launch_failure_is_reported(uctx):
    key, pub = keypair()
    offer_state(uctx)

    def broken(argv):
        raise OSError("blocked")

    agent = UpdateAgent(uctx, WorkerChannel(uctx.db), lambda t, m: None, clock=Clock(),
                        get=Release(key), kind="installed", current="1.0.0", keys=(pub,),
                        launch=broken)
    agent.request_install("1.2.0", stop_backup=False)
    run(agent)
    assert not agent.exit_requested
    assert state(uctx)["update_error"] == "Could not start the installer"
    assert not any(updates_dir(uctx).glob("*"))


def test_leftovers_removed_at_start_but_not_while_pending(uctx):
    folder = updates_dir(uctx)
    folder.mkdir(parents=True)
    (folder / "old-setup.exe").write_bytes(b"x")
    agent = make(uctx, Release(keypair()[0]), (), [])
    agent.cleanup_leftovers()
    assert not any(folder.glob("*"))
    (folder / "partial.part").write_bytes(b"x")
    offer_state(uctx)
    agent.request_install("1.2.0", stop_backup=False)
    agent.cleanup_leftovers()
    assert (folder / "partial.part").exists()


def test_failed_setup_is_not_started_again(uctx):
    """Setup ran but this version is still here: report it, never loop on it."""
    key, pub = keypair()
    offer_state(uctx)
    first_launch = []
    first = make(uctx, Release(key), (pub,), first_launch)
    first.request_install("1.2.0", stop_backup=False)
    run(first)
    assert first.exit_requested and len(first_launch) == 1
    launched = []
    again = make(uctx, Release(key), (pub,), launched)     # old version starts again
    assert not again.holds_backups()
    run(again)
    assert launched == []
    s = state(uctx)
    assert s["update_pending"] is None and s["update_progress"] is None
    assert s["update_error"] == "The update did not finish installing"


def test_cancel_after_download_before_launch(uctx):
    """Cancel between the finished thread and the next tick: nothing starts, nothing stale."""
    key, pub = keypair()
    offer_state(uctx)
    launched, get = [], Release(key)
    agent = make(uctx, get, (pub,), launched)
    agent.request_install("1.2.0", stop_backup=False)
    agent.tick(False)
    agent._install_thread.join(10)
    agent.cancel()
    agent.tick(False)
    assert launched == [] and state(uctx)["update_pending"] is None
    assert not any(updates_dir(uctx).glob("*"))
    calls = len(get.calls)
    agent.request_install("1.2.0", stop_backup=False)       # a new request downloads again
    run(agent)
    assert len(launched) == 1 and len(get.calls) > calls


def test_cancel_while_verifying_never_launches(uctx, monkeypatch):
    import app.updates.agent as agent_mod
    key, pub = keypair()
    offer_state(uctx)
    entered, gate = threading.Event(), threading.Event()
    real = agent_mod.check_setup

    def slow_check(*args):
        entered.set()
        gate.wait(10)
        return real(*args)

    monkeypatch.setattr(agent_mod, "check_setup", slow_check)
    launched = []
    agent = make(uctx, Release(key), (pub,), launched)
    agent.request_install("1.2.0", stop_backup=False)
    agent.tick(False)
    assert entered.wait(10)
    agent.cancel()
    gate.set()
    agent._install_thread.join(10)
    agent.tick(False)
    assert launched == [] and state(uctx)["update_pending"] is None


@pytest.mark.parametrize("kind", ["portable", "source"])
def test_only_an_installed_copy_installs(uctx, kind):
    """Copies share the data folder: an offer an installed copy published is not theirs."""
    key, pub = keypair()
    offer_state(uctx)                                       # installable: True
    make(uctx, Release(key), (pub,), []).request_install("1.2.0", stop_backup=False)
    launched = []
    other = UpdateAgent(uctx, WorkerChannel(uctx.db), lambda t, m: None, clock=Clock(),
                        get=Release(key), kind=kind, current="1.0.0", keys=(pub,),
                        launch=launched.append)
    assert not other.holds_backups()
    assert other.request_install("1.2.0", stop_backup=False) == "not_available"
    run(other)
    assert launched == []


def test_a_failed_setup_opens_the_version_that_is_still_there():
    """The worker and the window have closed for Setup. When Setup fails, nothing else would
    start the backups again before the next Windows sign-in. (Checked with a real Setup too.)"""
    from pathlib import Path
    iss = Path(__file__).parents[1].joinpath("installer", "PhotoVault.iss").read_text(encoding="utf-8")
    code = iss[iss.index("[Code]"):]
    body = code[code.index("procedure DeinitializeSetup"):]
    body = body[:body.index("\nend;")]
    assert "not Installed" in body and "RELAUNCH" in body and "PhotoVault.exe" in body
