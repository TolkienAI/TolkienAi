"""The always-on launcher on Windows: a per-user Scheduled Task named "TolkienAI".

Why a Scheduled Task and not a Windows Service (the choice this slice had to make):

* The Linux unit is a USER systemd unit kept alive after logoff by linger: it runs as the owner, with the
  owner's ~/.tolkienai, and needs no root. The faithful Windows equivalent is a task that runs as the owner.
  A real Windows Service runs as SYSTEM/LocalService (or needs the owner's password stored in the service
  manager); as SYSTEM it could not see the owner-only ACLs on the owner's own data, the sandbox's restricted
  token would be derived from SYSTEM, and installing it needs an administrator.
* It is the shape already in use on this machine: Hermes_Gateway is a per-user task with a logon trigger,
  restart-on-failure and no time limit. One convention, one place to look (Task Scheduler).
* It gives what systemd gave: start at boot/logon, restart on failure (every minute, up to 999 times), no
  time limit, no battery stop, and `service stop/start/status` the way `systemctl --user` does.

Persistence, best first (install tries them in this order and says which it got):
  1. S4U logon + BOOT trigger   — starts at boot, survives logoff, no password stored. Needs an elevated
                                  shell (Windows only lets an administrator register a boot trigger).
  2. S4U logon + LOGON trigger  — starts at logon, survives logoff.
  3. Interactive + LOGON trigger — starts at logon, ends at logoff (what Hermes_Gateway does).
Standard library only; it drives schtasks.exe.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from . import hostos, paths

TASK_NAME = "TolkienAI"
_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"

MODES = (
    ("boot", "S4U", "<BootTrigger><Enabled>true</Enabled></BootTrigger>",
     "starts at boot, survives logoff"),
    ("logon-s4u", "S4U", "<LogonTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></LogonTrigger>",
     "starts at logon, survives logoff (no start after a reboot until you log in)"),
    ("logon", "InteractiveToken", "<LogonTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></LogonTrigger>",
     "starts at logon, stops at logoff (no start after a reboot until you log in)"),
)


class ServiceError(Exception):
    pass


def _schtasks() -> str:
    return hostos.windows_dir() + "\\System32\\schtasks.exe"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([_schtasks(), *args], capture_output=True, timeout=60,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def _text(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout + proc.stderr).decode("oem", "replace").strip()


def task_xml(trigger: str, logon_type: str, *, python: str | None = None, repo: Path | None = None) -> str:
    """The task definition. The action runs `python -m tolkienai serve` from the repo with output appended to
    logs/service.out.log (what the systemd unit's StandardOutput=append: does)."""
    python = python or sys.executable
    repo = Path(repo or paths.REPO_ROOT)
    log = repo / "logs" / "service.out.log"
    command_line = f'/d /c "set PYTHONUNBUFFERED=1&& "{python}" -m tolkienai serve >> "{log}" 2>&1"'
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="{_NS}">
  <RegistrationInfo><Description>TolkienAI personal agent (user task; see tolkienai/winservice.py)</Description></RegistrationInfo>
  <Triggers>{trigger}</Triggers>
  <Principals><Principal id="Author"><UserId>{hostos.current_user_sid()}</UserId><LogonType>{logon_type}</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
  </Settings>
  <Actions Context="Author"><Exec><Command>{hostos.windows_dir()}\\System32\\cmd.exe</Command><Arguments>{escape(command_line)}</Arguments><WorkingDirectory>{escape(str(repo))}</WorkingDirectory></Exec></Actions>
</Task>
"""


def install(*, only: str | None = None) -> tuple[str, str]:
    """Register the task. Returns (mode, what it means). Raises ServiceError with every refusal if none took."""
    if not hostos.IS_WINDOWS:
        raise ServiceError("this is the Windows launcher; on Linux the service is the systemd user unit")
    (paths.REPO_ROOT / "logs").mkdir(parents=True, exist_ok=True)
    refusals = []
    for mode, logon_type, trigger, meaning in MODES:
        if only and mode != only:
            continue
        with tempfile.TemporaryDirectory(prefix="tolkienai-task-") as tmp:
            xml = Path(tmp) / "task.xml"
            xml.write_text(task_xml(trigger, logon_type), encoding="utf-16")
            done = _run("/Create", "/TN", TASK_NAME, "/XML", str(xml), "/F")
        if done.returncode == 0:
            return mode, meaning
        refusals.append(f"{mode}: {_text(done)[:160]}")
    raise ServiceError("Task Scheduler refused every form of the task:\n  " + "\n  ".join(refusals) +
                       "\nRun this from an elevated (Administrator) PowerShell to allow the boot trigger.")


def uninstall() -> str:
    done = _run("/Delete", "/TN", TASK_NAME, "/F")
    if done.returncode != 0:
        raise ServiceError(_text(done)[:300])
    return "removed"


def start() -> str:
    done = _run("/Run", "/TN", TASK_NAME)
    if done.returncode != 0:
        raise ServiceError(_text(done)[:300])
    return "started"


def stop() -> str:
    done = _run("/End", "/TN", TASK_NAME)
    if done.returncode != 0:
        raise ServiceError(_text(done)[:300])
    return "stopped"


def status() -> dict:
    """{'installed': bool, 'state': 'Running'|'Ready'|..., 'logon_mode': ..., 'trigger': ...}"""
    done = _run("/Query", "/TN", TASK_NAME, "/XML")
    if done.returncode != 0:
        return {"installed": False}
    xml = done.stdout.decode("utf-16", "replace") if done.stdout[:2] in (b"\xff\xfe", b"\xfe\xff") \
        else done.stdout.decode("utf-8", "replace")
    info = {"installed": True,
            "trigger": "boot" if "<BootTrigger" in xml else "logon" if "<LogonTrigger" in xml else "other",
            "logon_type": "S4U" if "<LogonType>S4U" in xml else "InteractiveToken"}
    listing = _run("/Query", "/TN", TASK_NAME, "/FO", "CSV", "/NH")
    parts = _text(listing).replace('"', "").split(",")
    info["state"] = parts[2] if len(parts) >= 3 else "unknown"
    return info
