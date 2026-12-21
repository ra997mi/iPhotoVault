import threading
import time

import pytest

from app.config import Settings
from app.downloader.process import IcloudpdProcess
from app.icloud.auth import AuthService, AuthState, InvalidTransition
from app.icloud.commands import auth_args, download_args
from app.icloud.locator import locate
from app.icloud.output_parser import Ev, Prompt, detect_prompt, parse_line
from app.security.credentials import apple_id_secret_name
from app.security.icloudpd_guard import UnsafeIcloudpdArgument
from app.storage.layout import LibraryLayout
from app.workers.locks import FileLock


# ---------------------------------------------------------------- parser
@pytest.mark.parametrize("line,kind", [
    ("2026-12-18 10:00:00 INFO     Two-factor authentication is required (2fa)", Ev.AUTH_2FA_REQUIRED),
    ("2026-12-18 10:00:00 INFO     Authentication completed successfully", Ev.AUTH_SUCCESS),
    ("2026-12-18 10:00:00 ERROR    Invalid email/password combination. Apple says: \"x\" (-20101)", Ev.AUTH_FAILED),
    ("2026-12-18 10:00:00 INFO     Downloading 1234 original photos and videos to D:\\PV\\Photos ...", Ev.DOWNLOAD_PLAN),
    ("2026-12-18 10:00:00 INFO     Downloaded D:\\PV\\Photos\\2025\\2025-06\\IMG_1.HEIC", Ev.DOWNLOADED),
    ("2026-12-18 10:00:00 ERROR    Connection lost while downloading x: boom", Ev.CONNECTION_ERROR),
    ("2026-12-18 10:00:00 INFO     All photos and videos have been downloaded", Ev.ALL_DONE),
    ("2026-12-18 10:00:00 ERROR    iCloud listed only 3 of 9 items in the library", Ev.LISTING_INCOMPLETE),
    ("2026-12-18 10:00:00 ERROR    Web access to iCloud data is disabled: turn it on", Ev.ADP_WEB_ACCESS_DISABLED),
    ("2026-12-19 23:19:32 INFO     Apple iCloud is temporary refusing to serve icloudpd", Ev.APPLE_REFUSING),
    ("  a: (•••) •••-••12", Ev.DEVICE_OPTION),
    ("something unexpected", Ev.LOG),
])
def test_parse_line(line, kind):
    assert parse_line(line).kind == kind


def test_download_plan_details():
    ev = parse_line("2026-12-18 10:00:00 INFO     Downloading 42 original,adjusted photos and videos to D:\\x ...")
    assert ev.data["count"] == "42" and ev.data["dir"] == "D:\\x"


@pytest.mark.parametrize("text,prompt", [
    ("Please enter two-factor authentication code or device index (a..b) to send SMS with a code: ", Prompt.CODE_OR_DEVICE),
    ("Please enter two-factor authentication code: ", Prompt.CODE),
    ("Please enter two-factor authentication code that you received over SMS: ", Prompt.SMS_CODE),
    ("iCloud Password for me@example.com:", Prompt.PASSWORD),
    ("Please enter two-factor", None),
])
def test_detect_prompt(text, prompt):
    assert detect_prompt(text) == prompt


# ---------------------------------------------------------------- commands
def test_auth_args_are_safe(tmp_path):
    args = auth_args(" Me@Example.com ", tmp_path, Settings(advanced_data_protection=True))
    assert args[-2:] == ["--username", "me@example.com"]
    assert "--auth-only" in args and "--adp-web-access" in args
    assert "keyring" in args and "-p" not in args and "--password" not in args


def test_download_args_layout(tmp_path):
    layout = LibraryLayout(tmp_path / "PV")
    s = Settings(download_edited_versions=True)
    args = download_args("a@b.com", tmp_path, layout, s, incremental=True)
    assert args.count("--size") == 2
    assert str(layout.videos_dir) in args and str(layout.live_dir) in args
    assert "--until-found" in args and "--set-exif-datetime" not in args
    full = download_args("a@b.com", tmp_path, layout, s, incremental=False)
    assert "--until-found" not in full


def test_hidden_download_args_use_hidden_folder(tmp_path):
    layout = LibraryLayout(tmp_path / "PV")
    hidden = layout.hidden
    args = download_args("a@b.com", tmp_path, hidden, Settings(), incremental=False, album="Hidden")
    assert args[args.index("--album") + 1] == "Hidden"
    assert args[args.index("--directory") + 1] == str(tmp_path / "PV" / "Hidden" / "Photos")
    assert args[args.index("--video-directory") + 1] == str(tmp_path / "PV" / "Hidden" / "Videos")
    assert args[args.index("--live-photo-directory") + 1] == str(tmp_path / "PV" / "Hidden" / "LivePhotos")
    assert "--album" not in download_args("a@b.com", tmp_path, layout, Settings(), incremental=False)


def test_layout_scans_hidden_folders_and_keys_paths_from_backup_root(tmp_path):
    layout = LibraryLayout(tmp_path / "PV")
    root = tmp_path / "PV"
    assert layout.media_dirs() == [root / "Photos", root / "Videos", root / "LivePhotos",
                                   root / "Hidden" / "Photos", root / "Hidden" / "Videos",
                                   root / "Hidden" / "LivePhotos"]
    live = root / "Hidden" / "LivePhotos" / "2025" / "IMG_1.MOV"
    assert layout.classify(live) == ("live_photo_video", "live_video")
    assert layout.relative(root / "Hidden" / "Photos" / "a.jpg") == "Hidden\\Photos\\a.jpg"
    # without separate folders everything of Hidden lands in Hidden\Photos
    flat = LibraryLayout(root, separate_videos=False, separate_live_photos=False)
    assert flat.media_dirs() == [root / "Photos", root / "Hidden" / "Photos"]


def test_process_refuses_unsafe_args():
    with pytest.raises(UnsafeIcloudpdArgument):
        IcloudpdProcess(["icloudpd"], ["--auto-delete"])


def test_locator_uses_override(fake_cloud):
    info = locate()
    assert info.version == (1, 36, 2) and info.supported


# ---------------------------------------------------------------- auth service
class Recorder:
    def __init__(self):
        self.states = []
        self.snapshots = []
        self.db = []
        self.event = threading.Event()

    def change(self, status):
        self.states.append(status.state)
        self.snapshots.append(status)
        if status.state == AuthState.NEEDS_CODE:
            self.event.set()

    def db_status(self, apple_id, status):
        self.db.append((apple_id, status))


@pytest.fixture
def auth(tmp_path, fake_cloud, memory_store):
    rec = Recorder()
    svc = AuthService(session_dir=tmp_path / "session", settings_provider=Settings,
                      password_store=memory_store, on_change=rec.change,
                      on_db_status=rec.db_status, engine=fake_cloud.engine)
    (tmp_path / "session").mkdir()
    svc.rec = rec
    return svc


def test_sign_in_with_valid_session(auth, memory_store):
    auth.sign_in("me@example.com", "secret-password")
    status = auth.wait(30)
    assert status.state == AuthState.SIGNED_IN
    assert memory_store.get_secret("me@example.com") == "secret-password"
    assert auth.rec.db[-1] == ("me@example.com", "authenticated")


def test_sign_in_with_two_factor_code(auth, fake_cloud):
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "secret-password")
    assert auth.rec.event.wait(30)
    assert auth.status.state == AuthState.NEEDS_CODE
    assert auth.status.sms_options == [("a", "(•••) •••-••12")]
    with pytest.raises(ValueError):
        auth.submit_code("12")
    auth.submit_code("123 456")
    assert auth.wait(30).state == AuthState.SIGNED_IN


def test_sign_in_via_sms(auth, fake_cloud):
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)
    auth.rec.event.clear()
    auth.request_sms("a")
    assert auth.rec.event.wait(30)
    assert auth.status.code_via_sms
    auth.submit_code("123456")
    assert auth.wait(30).state == AuthState.SIGNED_IN


def test_fast_code_prompt_after_sms_request_is_not_overwritten(auth, fake_cloud):
    """icloudpd may ask for the code before request_sms returns; the prompt must win."""
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)
    auth.rec.event.clear()
    real_answer = auth._answer

    def answer_then_wait_for_prompt(text):
        real_answer(text)
        assert auth.rec.event.wait(30)      # icloudpd has already asked for the code

    auth._answer = answer_then_wait_for_prompt
    auth.request_sms("a")
    assert auth.status.state == AuthState.NEEDS_CODE and auth.status.code_via_sms
    auth.submit_code("123456")
    assert auth.wait(30).state == AuthState.SIGNED_IN


def test_fast_sign_in_after_code_is_not_overwritten(auth, fake_cloud):
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)
    real_answer = auth._answer

    def answer_then_wait_for_finish(text):
        real_answer(text)
        auth._thread.join(30)               # icloudpd has already finished signing in

    auth._answer = answer_then_wait_for_finish
    auth.submit_code("123456")
    assert auth.status.state == AuthState.SIGNED_IN


def test_code_after_sign_in_ended_keeps_final_status(auth, fake_cloud):
    fake_cloud.set(auth="badpw")
    auth.sign_in("me@example.com", "wrong-pass")
    assert auth.wait(30).state == AuthState.FAILED
    with pytest.raises(RuntimeError):
        auth.submit_code("123456")
    assert auth.status.state == AuthState.FAILED


def test_wrong_code(auth, fake_cloud):
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)
    auth.submit_code("000000")
    s = auth.wait(30)
    assert s.state == AuthState.FAILED and "code was not accepted" in s.message


def test_wrong_password(auth, fake_cloud):
    fake_cloud.set(auth="badpw")
    auth.sign_in("me@example.com", "wrong-pass")
    s = auth.wait(30)
    assert s.state == AuthState.FAILED and "did not accept" in s.message


def test_no_session_needs_password(auth, fake_cloud):
    fake_cloud.set(auth="no_session")
    auth.sign_in("me@example.com")
    assert auth.wait(30).state == AuthState.NEEDS_PASSWORD


def test_network_failure_message(auth, fake_cloud):
    fake_cloud.set(auth="network")
    auth.sign_in("me@example.com", "pw-123456")
    s = auth.wait(30)
    assert s.state == AuthState.FAILED and "internet" in s.message


def test_apple_refusing_sign_ins_is_named(auth, fake_cloud):
    fake_cloud.set(auth="throttled")
    auth.sign_in("me@example.com", "pw-123456")
    s = auth.wait(30)
    assert s.state == AuthState.FAILED
    assert "Apple" in s.message and "few hours" in s.message


def test_background_check_reports_apple_refusing_and_keeps_state(auth, fake_cloud):
    fake_cloud.set(auth="throttled")
    auth._force(AuthState.SIGNED_IN)
    assert auth.check_session("me@example.com") == AuthState.SIGNED_IN
    # The page shows "Checking..." until the check reports, whatever the answer.
    assert "few hours" in auth.rec.snapshots[-1].message


def test_check_does_not_start_icloudpd_during_a_sign_in(auth, fake_cloud):
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)                  # sign-in waits for the code
    runs = len(fake_cloud.calls())
    auth.check_session("me@example.com")
    assert len(fake_cloud.calls()) == runs          # Apple was not asked a second time
    assert auth.status.state == AuthState.NEEDS_CODE
    auth.cancel()
    auth.wait(30)


def test_password_not_remembered_when_asked(auth, memory_store):
    auth.sign_in("me@example.com", "pw-forget-me", remember=False)
    assert auth.wait(30).state == AuthState.SIGNED_IN
    assert memory_store.get_secret("me@example.com") is None


def test_cancel_sign_in(auth, fake_cloud):
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)
    auth.cancel()
    assert auth.wait(30).state in (AuthState.SIGNED_OUT, AuthState.FAILED)


def test_background_check_detects_expiry_without_prompting(auth, fake_cloud):
    fake_cloud.set(session_valid=False)
    auth._force(AuthState.SIGNED_IN)
    start = time.monotonic()
    assert auth.check_session("me@example.com") == AuthState.EXPIRED
    assert time.monotonic() - start < 20
    assert AuthState.NEEDS_CODE not in auth.rec.states


def test_background_check_valid(auth):
    assert auth.check_session("me@example.com") == AuthState.SIGNED_IN


def test_sign_out_removes_session_and_password(auth, memory_store, tmp_path):
    auth.sign_in("me@example.com", "pw-123456")
    auth.wait(30)
    (tmp_path / "session" / "meexamplecom.session").write_text("token")
    auth.sign_out("me@example.com")
    assert [p.name for p in (tmp_path / "session").iterdir()] == [".session.lock"]
    assert memory_store.get_secret("me@example.com") is None
    assert auth.status.state == AuthState.SIGNED_OUT


def test_invalid_transition_rejected(auth):
    with pytest.raises(InvalidTransition):
        auth._set(AuthState.SIGNED_IN)


def test_session_lock_blocks_second_holder(tmp_path):
    a, b = FileLock(tmp_path / "x.lock"), FileLock(tmp_path / "x.lock")
    assert a.acquire()
    assert not b.acquire(timeout=0.2)
    a.release()
    assert b.acquire()
    b.release()


def test_session_lock_held_by_another_thread_blocks(tmp_path):
    # One AuthService (so one FileLock) serves both the sign-in thread and the
    # "Check connection" thread; each must wait for the other.
    lock = FileLock(tmp_path / "x.lock")
    held, done = threading.Event(), threading.Event()

    def holder():
        lock.acquire()
        held.set()
        done.wait(10)
        lock.release()

    t = threading.Thread(target=holder)
    t.start()
    try:
        assert held.wait(10)
        assert not lock.acquire(timeout=0.2)
    finally:
        done.set()
        t.join(10)
    assert lock.acquire(timeout=5)
    lock.release()


def test_wait_exit_does_not_stop_process():
    import sys
    proc = IcloudpdProcess([sys.executable, "-c", "import time; time.sleep(1.5)"], []).start()
    assert proc.wait_exit(0.2) is False
    assert proc.running                      # unlike wait(), a timeout leaves it running
    assert proc.wait_exit(5) is True
    assert proc.wait(5) == 0


def test_code_prompt_notifies_once_with_its_details(auth, fake_cloud):
    """Listeners (the window) get one "needs code" status that already carries the SMS options,
    not a bare one followed by a second, completed one."""
    fake_cloud.set(auth="2fa")
    auth.sign_in("me@example.com", "pw-123456")
    assert auth.rec.event.wait(30)
    time.sleep(0.5)                      # let any follow-up notification arrive
    needs = [s for s in auth.rec.snapshots if s.state == AuthState.NEEDS_CODE]
    assert len(needs) == 1
    assert needs[0].sms_options and needs[0].sms_options == auth.status.sms_options
    assert needs[0].code_via_sms is False


# ------------------------------------------------ what a check or a cancel leaves behind
@pytest.fixture
def db_log(auth):
    log = []
    auth.on_db_status = lambda apple_id, status: log.append(status)
    return log


def test_a_check_that_could_not_be_made_changes_no_record(auth, fake_cloud, db_log):
    """Offline, the check says nothing about the session: it must not turn "expired" back
    into "authenticated" (the worker would start signing in again)."""
    fake_cloud.set(auth="network")
    auth._force(AuthState.SIGNED_IN)
    auth.check_session("me@example.com")
    assert db_log == [] and "internet" in auth.status.message


def test_a_good_check_after_an_expired_session_is_recorded(auth, db_log):
    """Otherwise the page says "Signed in" while backups stay blocked."""
    auth._force(AuthState.EXPIRED)
    assert auth.check_session("me@example.com") == AuthState.SIGNED_IN
    assert db_log[-1] == "authenticated"


def test_wrong_password_does_not_replace_the_saved_one(auth, fake_cloud, memory_store):
    name = apple_id_secret_name("me@example.com")
    memory_store.set_secret(name, "good-password")
    fake_cloud.set(auth="badpw")
    auth.sign_in("me@example.com", "typo")
    auth.wait(30)
    assert memory_store.get_secret(name) == "good-password"


def test_wrong_first_password_is_not_kept(auth, fake_cloud, memory_store):
    fake_cloud.set(auth="badpw")
    auth.sign_in("me@example.com", "typo")
    auth.wait(30)
    assert memory_store.get_secret(apple_id_secret_name("me@example.com")) is None


def test_cancel_before_icloudpd_starts_contacts_nobody(auth, fake_cloud):
    """e.g. while a stopping backup still uses the session: no code may reach the iPhone."""
    from app.workers.locks import FileLock
    other = FileLock(auth.session_lock.path)
    assert other.acquire()
    try:
        auth.sign_in("me@example.com", "pw-123456")
        time.sleep(0.3)
        auth.cancel()
        assert auth.wait(10).state == AuthState.SIGNED_OUT
        assert not auth.busy
    finally:
        other.release()
    assert fake_cloud.calls() == []
