"""Handing an approved build merge to a process that is not the service.

Dreamed by Tolkien · Coded by Muse & Claude.

A merge ends by restarting `tolkienai.service`. systemd stops everything in a
unit's control group on restart, so neither the service nor a child of it can
carry a merge through: it would be killed between the commit and the health
check, and the roll-back that protects the live repo would never run.

So when the owner says yes to a merge from a paired device, the service only
RECORDS the yes (the approval queue, with the device's id) and asks systemd to
run the ordinary terminal command — `tolkienai builds approve <id>` — as its
own short-lived unit. That command finds the yes already given, and carries
the merge out exactly as it would from a terminal: same checks, same commit,
same restart, same roll-back. If systemd cannot do that, the yes is not
recorded at all and the owner is pointed at the terminal.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time

from .. import hostos, paths


class MergeRunner:
    def __init__(self, systemd_run: str | None = None):
        self._exe = systemd_run

    def _find(self) -> str | None:
        return self._exe or shutil.which("systemd-run", path="/usr/bin:/bin:/usr/local/bin")

    def problem(self) -> str | None:
        """Why a merge cannot be handed over from here, or None if it can."""
        if hostos.IS_WINDOWS:
            return "the builder is not available on Windows yet, so there is nothing to merge here"
        return None if self._find() else "systemd-run is not available on this machine"

    def command(self, job_id: str, note: str = "") -> list[str]:
        unit = "tolkienai-merge-" + re.sub(r"[^a-z0-9]+", "-", job_id.lower()).strip("-")[:60] + f"-{int(time.time())}"
        cmd = [self._find() or "systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}",
               f"--working-directory={paths.REPO_ROOT}", f"--description=TolkienAI merge of {job_id}",
               sys.executable or "/usr/bin/python3", "-m", "tolkienai", "builds", "approve", job_id]
        if note:
            cmd += ["--note", note]
        return cmd

    def start(self, job_id: str, note: str = "") -> str:
        """Start the merge in its own unit. Returns the unit name; raises OSError
        (with a plain reason) if it could not be started."""
        cmd = self.command(job_id, note)
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=20)
        except subprocess.TimeoutExpired:
            raise OSError("systemd-run did not answer in time") from None
        if proc.returncode != 0:
            raise OSError(proc.stderr.decode("utf-8", "replace").strip()[:300] or f"systemd-run exit {proc.returncode}")
        return next(part.split("=", 1)[1] for part in cmd if part.startswith("--unit="))
