"""'Start with Windows' through Windows Task Scheduler.

Why Task Scheduler and not a Windows Service: a service runs in session 0 under
another account and cannot read the signed-in user's Credential Manager entries
or DPAPI data, which icloudpd needs for the iCloud sign-in. A per-user task that
starts at sign-in runs as the user, needs no administrator rights, and Task
Scheduler restarts it if it crashes.
"""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

TASK_NAME = "PhotoVault\\Background Backup"


def worker_command() -> tuple[str, str]:
    """(program, arguments) that start the background worker."""
    if getattr(sys, "frozen", False):
        from app.workers.launcher import windowed_executable
        return windowed_executable(), "--worker"
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.exists() else sys.executable)
    return exe, "-m app.main --worker"


def current_user() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME") or getpass.getuser()
    return f"{domain}\\{user}" if domain else user


def build_task_xml(program: str, arguments: str, working_dir: str, user: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Backs up iCloud Photos to this PC with PhotoVault.</Description>
    <URI>\\{escape(TASK_NAME)}</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
      <Delay>PT30S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(program)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(working_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str, runner=subprocess.run) -> subprocess.CompletedProcess:
    return runner(["schtasks", *args], capture_output=True, text=True,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def register(runner=subprocess.run) -> tuple[bool, str]:
    program, arguments = worker_command()
    working = str(Path(program).parent if getattr(sys, "frozen", False)
                  else Path(__file__).resolve().parents[2])
    xml = build_task_xml(program, arguments, working, current_user())
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-16") as fh:
        fh.write(xml)
        path = fh.name
    try:
        r = _schtasks("/Create", "/TN", TASK_NAME, "/XML", path, "/F", runner=runner)
        return r.returncode == 0, (r.stdout or r.stderr).strip()
    finally:
        os.unlink(path)


def unregister(runner=subprocess.run) -> tuple[bool, str]:
    r = _schtasks("/Delete", "/TN", TASK_NAME, "/F", runner=runner)
    return r.returncode == 0, (r.stdout or r.stderr).strip()


def exists(runner=subprocess.run) -> bool:
    return _schtasks("/Query", "/TN", TASK_NAME, runner=runner).returncode == 0


def refresh(runner=subprocess.run) -> tuple[bool, str]:
    """After an update: write the task again as this version wants it, but never switch
    "Start with Windows" on for someone who switched it off."""
    if sys.platform != "win32" or not exists(runner):
        return True, "Start with Windows is off"
    return register(runner)


def apply_setting(enabled: bool, runner=subprocess.run) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Start with Windows is only available on Windows"
    return register(runner) if enabled else unregister(runner)
