"""The builder-driver: the chief's side of a build, start to finish.

  build()    preflight -> staging copy -> seal check -> prompt -> detached launch
  refresh()  watch one job: alive? ended how? -> verify -> ask the owner
  decide()   the owner's yes / no, through the approval queue
  tick()     refresh everything, lapse what has lapsed, prune what is due

Rules the code holds to:
* The builder's own words are never evidence. Status comes from the process
  table, the log files, git, and tests the chief runs itself.
* Nothing reaches the live repo or the live service without an approved
  request in the approval queue. The watcher never merges and never relaunches.
* The builder gets no secrets: a jail with an empty home, and a short-lived
  Claude sign-in token that cannot be renewed (never the renewable sign-in).
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

from .. import hostos, paths
from ..approvals import (ABANDONED, APPROVED, DENIED as Q_DENIED, EXPIRED as Q_EXPIRED, PENDING, ApprovalError,
                         ApprovalQueue)
from ..audit import AuditLog
from ..config import load_config
from ..secrets import Secrets
from . import jobs as J
from . import prompting, staging as stg, verifier, watcher

MERGE_KIND = "build_merge"
PASS_MARGIN_S = 120                     # a build is stopped this long before its sign-in pass lapses


def hm(seconds: float) -> str:
    """A length of time in plain words: 45 min, 2 h 05 min."""
    minutes = max(0, int(seconds // 60))
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"
JAILED_CLAUDE = "/opt/claude-code"      # Claude Code's program folder, as the jail shows it (read-only)


class BuildRefused(Exception):
    """A build (or a merge step) was not started. The message says why, in plain words."""


# Windows Phase 1: the builder (self-build) is a developer feature that depends on Linux user-namespace
# sandboxing, /proc and systemd. It is not ported and stays OFF; it refuses cleanly instead of half-working.
WINDOWS_REFUSAL = ("The builder (self-build) is not available on Windows yet. It relies on Linux sandboxing that "
                   "has not been ported, so it stays off here and nothing was started. Run builds on a Linux host.")


class ServiceControl:
    """Restart the live service and ask it whether it is healthy."""

    def __init__(self, unit: str, health_url: str, wait_s: float = 30.0):
        self.unit, self.health_url, self.wait_s = unit, health_url, wait_s

    def restart(self) -> bool:
        try:
            return subprocess.run(["systemctl", "--user", "restart", self.unit], timeout=90,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def healthy(self) -> tuple[bool, str]:
        deadline = time.time() + self.wait_s
        last = "no answer"
        while True:
            try:
                with urllib.request.urlopen(self.health_url, timeout=5) as resp:
                    body = json.load(resp)
                if body.get("ok") is True:
                    return True, f"healthy · version {body.get('version')} · pid {body.get('pid')}"
                last = "answered, but not ok"
            except (OSError, ValueError) as exc:
                last = f"no answer ({getattr(exc, 'reason', exc)})"
            if time.time() >= deadline:
                return False, last
            time.sleep(1.0)


class Builder:
    def __init__(self, cfg: dict | None = None, *, live: Path | None = None, build_root: Path | None = None,
                 logs_dir: Path | None = None, store: J.JobStore | None = None, queue: ApprovalQueue | None = None,
                 audit: AuditLog | None = None, usage: J.BuilderUsage | None = None,
                 service: ServiceControl | None = None, secrets: Secrets | None = None,
                 home: Path | None = None, clock: Callable[[], float] = time.time):
        if hostos.IS_WINDOWS:
            raise BuildRefused(WINDOWS_REFUSAL)
        self.cfg = cfg or load_config()
        self.bcfg = dict(self.cfg.get("builder") or {})
        self.live = Path(live) if live else paths.REPO_ROOT
        self.build_root = Path(build_root) if build_root else self.live / ".build"
        self.logs_dir = Path(logs_dir) if logs_dir else self.live / "logs"
        self.home = Path(home) if home else Path.home()
        self.secrets = secrets or Secrets()
        self.audit = audit or AuditLog(redact=self.secrets.redact)
        self.queue = queue or ApprovalQueue(audit=self.audit)
        self.store = store or J.JobStore()
        self.usage = usage or J.BuilderUsage()
        svc = self.cfg.get("service") or {}
        self.service = service or ServiceControl(
            self.bcfg.get("service_unit", "tolkienai.service"),
            f"http://{svc.get('bind', '127.0.0.1')}:{svc.get('port', 8787)}/api/health",
            float(self.bcfg.get("health_wait_s", 30)))
        self._clock = clock
        self._children: dict[int, subprocess.Popen] = {}   # builders this very process started

    # -- small helpers ---------------------------------------------------
    def _expand(self, value: str) -> Path:
        return Path(str(value).replace("~", str(self.home), 1)) if str(value).startswith("~") else Path(value)

    def claude_exe(self) -> Path:
        return Path(os.path.realpath(self._expand(self.bcfg.get("claude_bin", "claude"))))

    def expected_model(self) -> str:
        return str(self.bcfg.get("expected_model", "claude-fable-5-2"))

    def _signin(self) -> tuple[str, float]:
        """The builder's pass: Claude Code's current access token and when it
        lapses. The renewable part of the sign-in is never read out."""
        path = self._expand(self.bcfg.get("claude_credentials", "~/.claude/.credentials.json"))
        try:
            oauth = json.loads(path.read_text(encoding="utf-8"))["claudeAiOauth"]
            return str(oauth["accessToken"]), float(oauth["expiresAt"]) / 1000.0
        except (OSError, ValueError, KeyError, TypeError):
            raise BuildRefused("Claude Code is not signed in on this machine (no usable sign-in found). "
                               "Sign in once with `claude` in a terminal, then try again.") from None

    def _save(self, job: dict) -> dict:
        self.store.save(job)
        return job

    def _event(self, event: str, job: dict, **fields) -> None:
        self.audit.write(event, job_id=job["id"], slice=job.get("slice"), **fields)

    # -- Deliverable 2: the launcher --------------------------------------
    def min_signin_s(self, override: float | None = None) -> float:
        """How long the sign-in pass must still be good for before a build may
        start. A build cannot outlive its pass (the jail has nothing to renew it
        with), so this is the working time a build is promised at launch."""
        wanted = float(self.bcfg.get("min_signin_validity_s", 7200)) if override is None else float(override)
        return max(300.0, wanted)

    def preflight(self, min_signin_s: float | None = None) -> str:
        """Everything that must hold before a build starts. Returns the base commit."""
        dirty = stg.dirty(self.live)
        if dirty:
            shown = "\n".join("    " + line for line in dirty[:10])
            raise BuildRefused(
                f"The live repo {self.live} has uncommitted changes, so no build was started:\n{shown}"
                + (f"\n    … and {len(dirty) - 10} more" if len(dirty) > 10 else "")
                + "\nA build must start from a clean tree: commit or remove these first.")
        running = [job["id"] for job in self.store.all()
                   if job["status"] == J.RUNNING and watcher.is_alive(job.get("pid"), job.get("pid_start"))]
        if running:
            raise BuildRefused(f"Build {running[0]} is still running. One build at a time — they share one "
                               "Claude usage window.")
        exe = self.claude_exe()
        if not exe.is_file() or not os.access(exe, os.X_OK):
            raise BuildRefused(f"Claude Code was not found at {self._expand(self.bcfg.get('claude_bin', ''))}.")
        _, expires = self._signin()
        left = expires - self._clock()
        need = self.min_signin_s(min_signin_s)
        if left < need:
            raise BuildRefused(
                f"Claude Code's sign-in pass lapses in {hm(left)} (at {J.iso(expires)}), and a build cannot "
                f"outlive its pass. This build asks for at least {hm(need)}, so it was not started.\n"
                "The pass renews itself when Claude Code is next used on this machine after it lapses (a fresh "
                "one lasts about 8 hours); start the build then. For a job you know is short, lower the floor "
                "for this one build:  tolkienai build <prompt-file> --min-minutes N")
        probe = subprocess.run(stg.jail_command(net="none", cwd=Path("/"), home=self.home) + ["/bin/true", "true"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                               env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        if probe.returncode != 0:
            raise BuildRefused("The builder jail cannot be set up on this machine, and a builder never runs "
                               "outside it. No build was started.")
        return stg.head(self.live)

    def build(self, prompt_file: str | Path, slice_name: str | None = None, *, resume: str | None = None,
              report_path: str | None = None, test_command: list[str] | None = None,
              min_signin_s: float | None = None) -> dict:
        prompt_file = Path(prompt_file).expanduser().resolve()
        try:
            slice_prompt = prompt_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise BuildRefused(f"Cannot read the prompt file {prompt_file} ({exc.__class__.__name__}).") from None
        if not slice_prompt.strip():
            raise BuildRefused(f"The prompt file {prompt_file} is empty.")
        if len(slice_prompt.encode()) > 400_000:
            raise BuildRefused(f"The prompt file {prompt_file} is larger than 400 KB.")
        slice_name = (slice_name or prompt_file.stem.replace("-PROMPT", "").replace("_PROMPT", "")).strip()
        old = None
        if resume:
            old = self.refresh(resume)
            if old["status"] not in (J.LIMIT, J.FAILED) or old.get("resumed_by"):
                raise BuildRefused(f"Build {resume} is {old['status']}"
                                   + (f" and was already resumed by {old['resumed_by']}" if old.get("resumed_by") else "")
                                   + " — only a limit-stopped or failed build that still has its staging copy "
                                     "can be resumed.")
            if not Path(old["staging_dir"]).is_dir():
                raise BuildRefused(f"Build {resume} no longer has its staging copy.")
            if old.get("quarantined"):
                raise BuildRefused(f"Build {resume} is quarantined (secret-looking content) and cannot be resumed.")
        try:
            base = self.preflight(min_signin_s)
            if old and base != old["base_commit"]:
                raise BuildRefused(f"The live repo moved on since build {resume} started "
                                   f"({old['base_commit'][:7]} → {base[:7]}); start a fresh build instead.")
        except BuildRefused as exc:
            self.audit.write("build_refused", slice=slice_name, prompt_path=str(prompt_file),
                             why=str(exc).splitlines()[0])
            raise

        job_id = self.store.new_id(slice_name, self._clock())
        staging = Path(old["staging_dir"]) if old else self.build_root / job_id
        control = self.build_root / f"{job_id}.ctl"
        job = J.new_job(job_id, slice=slice_name, prompt_path=str(prompt_file), staging_dir=str(staging),
                        control_dir=str(control), base_commit=base,
                        log_path=str(self.logs_dir / f"{job_id}.json"), err_path=str(self.logs_dir / f"{job_id}.err"),
                        jail_log_path=str(control / "log" / "jail.log"),
                        report_path=report_path or (old or {}).get("report_path") or J.report_name(slice_name),
                        test_command=test_command or (old or {}).get("test_command"),
                        resumed_from=resume, expected_model=self.expected_model())
        self._save(job)
        try:
            if not old:
                stg.create(self.live, staging, base)
            problems = stg.seal_problems(staging, stg.hidden_dirs(self.home))
            if problems:
                return self._block(job, "staging is not sealed: " + "; ".join(problems[:5]))
            self._prepare_control(job, slice_prompt, old)
            self._launch(job)
        except (stg.StagingError, OSError) as exc:
            return self._block(job, f"could not stage or launch the build: {exc}")
        if old:
            old["resumed_by"] = job_id
            self._save(old)
        return job

    def _block(self, job: dict, why: str) -> dict:
        job.update(status=J.BLOCKED, status_detail=why, finished_at=J.iso(self._clock()))
        self._event("build_blocked", job, why=why)
        return self._save(job)

    def _prepare_control(self, job: dict, slice_prompt: str, old: dict | None) -> None:
        """The control folder sits beside staging, read-only to the builder: the
        assembled prompt, the hook and its settings. Keeping it out of staging
        keeps the diff clean."""
        control = Path(job["control_dir"])
        for sub in ("claude-home", "log"):
            (control / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(control, 0o700)
        staging = Path(job["staging_dir"])
        rules = paths.BUILDER_RULES.read_text(encoding="utf-8") if paths.BUILDER_RULES.is_file() else ""
        spec_file = staging / "SPEC.md"
        spec = spec_file.read_text(encoding="utf-8") if spec_file.is_file() and not spec_file.is_symlink() else ""
        prompt = prompting.assemble(
            job_id=job["id"], slice_name=job["slice"], staging=staging, control=control,
            base=job["base_commit"], report_path=job["report_path"], slice_prompt=slice_prompt, rules=rules,
            spec=spec, slice0_min=int(self.bcfg.get("slice0_tests_min", 31)),
            resumed_from=old["id"] if old else None,
            resume_why=(old or {}).get("status_detail", ""))
        (control / "PROMPT.md").write_text(prompt, encoding="utf-8")
        for name, source in (("tool_hook.py", paths.BUILDER_HOOK),
                             ("claim_stat.py", paths.BUILDER_HOOK.with_name("claim_stat.py"))):
            (control / name).write_bytes(source.read_bytes())
        hook = (f"/usr/bin/python3 -I {shlex.quote(str(control / 'tool_hook.py'))} "
                f"--staging {shlex.quote(str(staging))} --log {shlex.quote(job['jail_log_path'])} "
                f"--readable {shlex.quote(str(control))}")
        settings = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": hook}]}]}}
        (control / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def _launch(self, job: dict) -> None:
        staging, control = Path(job["staging_dir"]), Path(job["control_dir"])
        exe = self.claude_exe()
        package = exe.parent.parent if exe.parent.name == "bin" else exe.parent
        token, expires = self._signin()
        session_id = str(uuid.uuid4())
        flags = ["-p", "--model", str(self.bcfg.get("model_flag", "fable")), "--output-format", "json",
                 "--dangerously-skip-permissions", "--session-id", session_id,
                 "--settings", str(control / "settings.json"),
                 "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        env = {"HOME": str(self.home), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
               "LC_ALL": "C.UTF-8", "TERM": "dumb", "PYTHONDONTWRITEBYTECODE": "1", "DISABLE_AUTOUPDATER": "1",
               "CLAUDE_CONFIG_DIR": str(control / "claude-home"), "CLAUDE_CODE_OAUTH_TOKEN": token,
               # Tells the repo's own tests they are inside the builder jail, where the command
               # sandbox cannot work. The chief's verifying run never sets it (see verifier.py).
               "TOLKIENAI_BUILDER_JAIL": "1"}
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        read_fd, write_fd = os.pipe()
        inside = Path(JAILED_CLAUDE) / exe.relative_to(package)      # where the jail shows the program
        jail = stg.jail_command(net="host", cwd=staging, home=self.home, ro=[control],
                                ro_at=[(package, JAILED_CLAUDE)],
                                rw=[staging, control / "claude-home", control / "log"], status_fd=write_fd)
        shown_jail = [part for part in jail if part not in ("--status-fd", str(write_fd))]
        job["command"] = (
            f"cd {shlex.quote(str(staging))} && " + " ".join(shlex.quote(p) for p in shown_jail + [str(inside), *flags])
            + f" < {shlex.quote(str(control / 'PROMPT.md'))} > {shlex.quote(job['log_path'])}"
            + f" 2> {shlex.quote(job['err_path'])}"
            + "   # env: HOME PATH LANG CLAUDE_CONFIG_DIR TOLKIENAI_BUILDER_JAIL + CLAUDE_CODE_OAUTH_TOKEN "
              "(value not recorded)")
        self._event("build_launching", job, staging_dir=str(staging), base_commit=job["base_commit"],
                    prompt_path=job["prompt_path"], resumed_from=job.get("resumed_from"))
        try:
            with open(control / "PROMPT.md", "rb") as stdin, open(job["log_path"], "wb") as out, \
                    open(job["err_path"], "wb") as err:
                proc = subprocess.Popen(jail + [str(inside), "claude", *flags], stdin=stdin, stdout=out, stderr=err,
                                        env=env, cwd="/", pass_fds=(write_fd,), start_new_session=True)
        finally:
            os.close(write_fd)
        note = os.read(read_fd, 4096).decode("utf-8", "replace")
        os.close(read_fd)
        self._children[proc.pid] = proc
        now = self._clock()
        info = watcher.process_info(proc.pid)
        longest = float(self.bcfg.get("max_runtime_s", 18000))
        pass_left = max(60.0, expires - now - PASS_MARGIN_S)
        limit = min(longest, pass_left)
        job.update(pid=proc.pid, pid_start=info[0] if info else None, session_id=session_id,
                   started_at=J.iso(now), started_epoch=now, deadline_epoch=now + limit,
                   signin_pass_lapses_at=J.iso(expires), signin_left_s=int(expires - now),
                   time_limit_s=int(limit), time_limit_by="sign-in pass" if pass_left < longest else "max_runtime_s")
        if note != "ok":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            self._block(job, f"the builder jail could not be set up ({note[:200] or 'no status'}); nothing ran")
            return
        job.update(status=J.RUNNING, status_detail="builder running in staging")
        self._save(job)
        self._event("build_launched", job, pid=proc.pid, log_path=job["log_path"])

    # -- Deliverable 3: the watcher ----------------------------------------
    def refresh(self, job_id: str, *, execute_merges: bool = False) -> dict:
        """Bring one job's record up to date from direct checks. Safe to call
        from several processes: a job is worked on by one at a time."""
        with self.store.job_lock(job_id) as mine:
            job = self.store.load(job_id)
            if not mine:
                job["_note"] = "another process is checking this job right now; showing the stored record"
                return job
            if job["status"] == J.RUNNING:
                self._watch(job)
            if job["status"] == J.PASSED and job.get("merge") is None and not job.get("merge_blocked"):
                self._request_merge(job)
            if job.get("merge") == J.AWAITING:
                self._sync_merge(job, execute_merges)
            return self.store.load(job_id)

    def _reap(self, job: dict) -> None:
        child = self._children.get(job.get("pid") or -1)
        if child is not None and child.poll() is not None:
            del self._children[child.pid]

    def _watch(self, job: dict) -> None:
        self._reap(job)
        now = self._clock()
        job["last_checked_at"] = J.iso(now)
        job["report_exists"] = (Path(job["staging_dir"]) / job["report_path"]).is_file()
        job["jail_refusals"] = watcher.count_lines(job.get("jail_log_path", ""))
        if watcher.is_alive(job.get("pid"), job.get("pid_start")):
            seen = watcher.transcript_model(job["control_dir"], job.get("session_id", ""))
            if seen:
                job["model"] = seen
                if seen != job["expected_model"]:
                    self._kill(job)
                    self._finish_run(job)
                    self._close(job, J.BLOCKED, "model",
                                f"the builder is running on {seen}, not {job['expected_model']} — stopped; "
                                "nothing from this run will be merged")
                    return
            if now > float(job.get("deadline_epoch") or now + 1):
                self._kill(job)
                self._finish_run(job)
                if job.get("time_limit_by") == "sign-in pass":
                    self._close(job, J.FAILED, "signin-pass",
                                f"stopped after {hm(now - float(job.get('started_epoch') or now))}: its Claude "
                                f"sign-in pass was about to lapse ({job.get('signin_pass_lapses_at')}) and a build "
                                "cannot outlive its pass. The staging copy is kept; resume it once Claude Code "
                                "has a fresh pass.")
                else:
                    self._close(job, J.FAILED, "time-limit",
                                "stopped: the build ran past the configured maximum "
                                f"({hm(float(job.get('time_limit_s') or 0))}, builder.max_runtime_s). The staging "
                                "copy is kept; it can be resumed.")
                return
            self._save(job)
            return
        result = self._finish_run(job)
        out_text, err_text = watcher.read_text(job["log_path"]), watcher.read_text(job["err_path"])
        is_limit, reset = watcher.detect_limit(result, out_text, err_text)
        if is_limit:
            job["limit_reset"] = reset
            self._close(job, J.LIMIT, "usage-limit",
                        "stopped on the Claude usage limit" + (f" — {reset}" if reset else "")
                        + ". Not a failure: staging and logs are kept; resume after the reset.")
        elif result is None:
            self._close(job, J.FAILED, "no-result", "the builder ended without a readable result "
                        "(see the .err log); staging is kept")
        elif result.get("is_error"):
            self._close(job, J.FAILED, "builder-error",
                        f"the builder ended in an error ({result.get('terminal_reason') or 'unknown'}"
                        + (f", {result.get('api_error')}" if result.get("api_error") else "") + ")")
        elif job.get("model") != job["expected_model"]:
            self._close(job, J.BLOCKED, "model",
                        f"the build ran on {job.get('model') or 'an unknown model'}, not {job['expected_model']} — "
                        "nothing from this run will be merged")
        else:
            self._verify(job)

    def _kill(self, job: dict) -> None:
        if watcher.is_alive(job.get("pid"), job.get("pid_start")):
            try:
                os.killpg(int(job["pid"]), signal.SIGTERM)   # the jail's outer process kills everything inside
            except (ProcessLookupError, PermissionError):
                pass
            for _ in range(50):
                if not watcher.is_alive(job.get("pid"), job.get("pid_start")):
                    break
                time.sleep(0.1)
            else:
                try:
                    os.killpg(int(job["pid"]), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                time.sleep(0.2)
        self._reap(job)

    def _finish_run(self, job: dict) -> dict | None:
        """Record how the run ended, from Claude Code's own JSON output."""
        result = watcher.parse_result(watcher.read_text(job["log_path"]))
        job["finished_at"] = J.iso(self._clock())
        if result is not None:
            job.update(terminal_reason=result.get("terminal_reason"), is_error=bool(result.get("is_error")),
                       duration_ms=result.get("duration_ms"), duration_api_ms=result.get("duration_api_ms"),
                       num_turns=result.get("num_turns"), api_error=result.get("api_error"),
                       model_usage=J.summarise_model_usage(result.get("modelUsage")),
                       builder_said=str(result.get("result") or "")[:600])
            job["model"] = watcher.main_model(result) or job.get("model")
        else:
            job.update(terminal_reason="no-result", is_error=True,
                       duration_ms=int((self._clock() - float(job.get("started_epoch") or self._clock())) * 1000))
        if (job.get("model_usage") or {}).get("models"):
            job["usage_source"] = "result"
        else:
            # No result was written (stopped by the chief, or it fell over): the tokens were
            # still spent. Count them from the transcript the session wrote as it went.
            counted = watcher.transcript_usage(job["control_dir"], job.get("session_id", ""))
            if counted:
                job.update(model_usage=J.summarise_model_usage(counted), usage_source="transcript")
                job["model"] = job.get("model") or watcher.main_model({"modelUsage": counted})
        return result

    def _close(self, job: dict, status: str, failing: str | None, detail: str) -> None:
        job.update(status=status, status_detail=detail, failing_check=failing,
                   err_tail=watcher.tail(job["err_path"]))
        if status in (J.LIMIT, J.FAILED) and not job.get("quarantined") and Path(job["staging_dir"]).is_dir():
            job["resume_command"] = (f"tolkienai build {shlex.quote(job['prompt_path'])} "
                                     f"--slice {shlex.quote(job['slice'])} --resume {job['id']}")
        self._save(job)
        self.usage.record(job)
        self._event("build_finished", job, status=status, failing_check=failing, why=detail[:300],
                    terminal_reason=job.get("terminal_reason"), model=job.get("model"))

    def _verify(self, job: dict) -> None:
        result = verifier.verify(job, self.bcfg, live=self.live, home=self.home,
                                 secret_values=[v for v in (self.secrets.get(n) for n in self.secrets.names()) if v],
                                 verify_log=self.logs_dir / f"{job['id']}.verify.log")
        diff = result.pop("diff", None)
        job.update(checks=result["checks"], tests=result["tests"], warnings=result["warnings"],
                   secret_mentions=result["secret_mentions"], quarantined=result["quarantined"],
                   claims=result.get("claims"), dependencies=result.get("dependencies", []),
                   verified_at=J.iso(self._clock()), verify_log_path=str(self.logs_dir / f"{job['id']}.verify.log"))
        if diff is not None:
            job.update(diff_stat=diff.stat, diff_sha256=diff.sha256,
                       diff_counts={"files": diff.files, "added": diff.added, "removed": diff.removed},
                       files_changed=[f"{status} {path}" for status, path in diff.paths][:200])
        if result["ok"]:
            self._close(job, J.PASSED, None, "every scripted check passed")
        else:
            bad = next(c for c in result["checks"] if not c["ok"])
            said_ok = " (the builder's own report claimed success)" if job.get("is_error") is False else ""
            self._close(job, J.FAILED, bad["name"],
                        f"failed the scripted check '{bad['name']}': {bad['detail']}{said_ok}"
                        + (" — QUARANTINED, never mergeable" if result["quarantined"] else ""))

    # -- Deliverable 4: the merge gate --------------------------------------
    def merge_action(self, job: dict) -> str:
        counts = job["diff_counts"]
        return (f"Merge build {job['id']} ({job['slice']}): {counts['files']} files, +{counts['added']} / "
                f"-{counts['removed']}, from staging {job['staging_dir']} into {self.live}, then commit and "
                f"restart {self.service.unit}.")

    def _request_merge(self, job: dict) -> None:
        if job["status"] != J.PASSED or job.get("quarantined"):
            return
        extras = []
        if job.get("warnings"):
            extras.append("heads-up: " + "; ".join(job["warnings"]))
        if job.get("secret_mentions"):
            extras.append("names a secret (no value) in: " + ", ".join(job["secret_mentions"][:6]))
        tests = job.get("tests") or {}
        req = self.queue.request(
            kind=MERGE_KIND, action=self.merge_action(job),
            why="a build passed every scripted check; merging changes the live repo and restarts the service, "
                "so it needs your yes",
            effects=(f"applies exactly the verified diff (sha256 {job['diff_sha256'][:16]}…) as one commit; "
                     f"tests as counted by the chief: {tests.get('passed', 0)}/{tests.get('ran', 0)} passed; "
                     "rolls back if the service does not come back healthy. "
                     f"Full diff: tolkienai builds {job['id']} --diff"
                     + ("".join(" · " + extra for extra in extras))),
            timeout_s=float(self.bcfg.get("merge_approval_timeout_s", 600)),
            session="builder", door="builder", detached=True,
            meta={"job_id": job["id"], "diff_sha256": job["diff_sha256"]})
        job.update(merge=J.AWAITING, approval_id=req["id"], approval_expires_at=req["expires_at"],
                   merge_requests=(job.get("merge_requests") or []) + [req["id"]])
        self._save(job)

    def _sync_merge(self, job: dict, execute: bool) -> None:
        try:
            req = next((r for r in self.queue.list(include_closed=True) if r["id"] == job.get("approval_id")), None)
        except ApprovalError:
            req = None
        status = req["status"] if req else Q_EXPIRED
        if status == PENDING:
            return
        if status == APPROVED:
            if execute:
                self._merge(job, self.queue.consume(req["id"]))
            return
        if status == Q_DENIED:
            self._merge_closed(job, J.DENIED, req)
        elif status in (Q_EXPIRED, ABANDONED):
            self._merge_closed(job, J.EXPIRED, req)

    def _merge_closed(self, job: dict, state: str, req: dict | None) -> None:
        keep = float(self.bcfg.get("keep_after_no_s", 86400))
        job.update(merge=state, merge_decided_at=(req or {}).get("decided_at") or J.iso(self._clock()),
                   merge_decided_by=(req or {}).get("decided_by"),
                   keep_until_epoch=self._clock() + keep, keep_until=J.iso(self._clock() + keep))
        self._save(job)
        self._event("build_merge_closed", job, decision=state, approval_id=job.get("approval_id"),
                    note="nothing was merged and nothing restarted")

    def decide(self, job_id: str, approve: bool, *, by: str, note: str = "") -> dict:
        """The owner's answer, through the approval queue. On yes, this process
        carries out the merge."""
        job = self.refresh(job_id)
        if job.get("merge") != J.AWAITING:
            raise BuildRefused(self._why_not_decidable(job))
        try:
            self.queue.decide(job["approval_id"], approve, by=by, note=note)
        except ApprovalError as exc:
            # A yes already given through another door (plain `tolkienai approve`,
            # later Telegram) is the same yes: carry it out here, once.
            try:
                already = self.queue.get(job["approval_id"])["status"] == APPROVED
            except ApprovalError:
                already = False
            if not (approve and already):
                self.refresh(job_id)
                raise BuildRefused(str(exc)) from None
        return self.refresh(job_id, execute_merges=True)

    def _why_not_decidable(self, job: dict) -> str:
        if job.get("merge") == J.EXPIRED:
            return (f"The approval request for {job['id']} expired (no answer in time = no). Nothing was merged. "
                    f"To be asked again:  tolkienai builds request {job['id']}")
        if job.get("merge"):
            return f"Build {job['id']} is already {job['merge']} — nothing changed."
        return (f"Build {job['id']} is {job['status']}"
                + (f" ({job.get('status_detail')})" if job.get("status_detail") else "")
                + " — there is no merge waiting for a decision.")

    def request_again(self, job_id: str) -> dict:
        """Re-open the question for a passed build whose request expired."""
        with self.store.job_lock(job_id) as mine:
            job = self.store.load(job_id)
            if not mine:
                raise BuildRefused("Another process is working on this job; try again in a moment.")
            if job["status"] != J.PASSED or job.get("merge") != J.EXPIRED or job.get("quarantined"):
                raise BuildRefused(self._why_not_decidable(job) if job.get("merge") != J.EXPIRED else
                                   f"Build {job_id} cannot be asked about again.")
            if not Path(job["staging_dir"]).is_dir():
                raise BuildRefused(f"The staging copy of {job_id} has been pruned; run the build again.")
            diff = stg.diff(self.live, Path(job["staging_dir"]), job["base_commit"])
            if diff.sha256 != job["diff_sha256"]:
                raise BuildRefused(f"The staging copy of {job_id} changed after it was verified; it will not be "
                                   "offered for merge.")
            job["merge"] = None
            self._request_merge(job)
            return self.store.load(job_id)

    def _merge(self, job: dict, req: dict) -> None:
        """Carry out an approved merge. Any problem before the commit leaves the
        live repo untouched; an unhealthy service after it is rolled back."""
        self._event("build_merge_started", job, approval_id=req["id"], decided_by=req.get("decided_by"))
        staging = Path(job["staging_dir"])

        def fail(why: str) -> None:
            job.update(merge=J.MERGE_FAILED, merge_error=why)
            self._save(job)
            self.queue.finish(req["id"], "merge-failed")
            self._event("build_merge_failed", job, approval_id=req["id"], why=why[:300])

        applying = False
        try:
            if job["status"] != J.PASSED or job.get("quarantined"):
                return fail("the job is not a passed, mergeable build")
            if (req.get("meta") or {}).get("diff_sha256") != job["diff_sha256"]:
                return fail("the approval was for a different diff")
            diff = stg.diff(self.live, staging, job["base_commit"])
            if diff.sha256 != job["diff_sha256"]:
                return fail("the staging copy changed after it was verified; nothing was merged")
            dirty = stg.dirty(self.live)
            if dirty:
                return fail(f"the live repo has uncommitted changes ({dirty[0].strip()} …); nothing was merged")
            before = stg.head(self.live)
            if before != job["base_commit"]:
                # The live repo moved on since the build started: the same patch
                # must still apply, and the tests must pass again on the result.
                problem = self._recheck_on(before, diff, job)
                if problem:
                    return fail(problem)
            applying = True      # from here on the (clean) live tree may hold a half-applied patch
            stg.apply_patch(self.live, diff.patch)
            identity = [] if stg.git(self.live, "config", "--get", "user.name", check=False).strip() else \
                ["-c", "user.name=TolkienAI", "-c", "user.email=tolkienai@localhost"]
            message = (f"{job['slice']}: merge build {job['id']}\n\n"
                       f"Built in staging by the builder-driver from {job['base_commit'][:12]}, on {job.get('model')}.\n"
                       f"Verified by script: {job['diff_stat']}; tests {job['tests']['passed']}/{job['tests']['ran']} "
                       f"passed. Diff sha256 {job['diff_sha256']}.\n"
                       f"Approved by {req.get('decided_by')} (request {req['id']}).")
            stg.git(self.live, *identity, "commit", "--quiet", "--no-verify", "-m", message)
            merged = stg.head(self.live)
        except stg.StagingError as exc:
            if applying:         # the tree was clean before the patch: put it back exactly
                try:
                    stg.git(self.live, "reset", "--quiet", "--hard", before)
                except stg.StagingError:
                    pass
            return fail(f"the merge could not be applied: {exc}")

        job.update(merge_commit=merged, pre_merge_commit=before, merged_at=J.iso(self._clock()),
                   merge_approved_by=req.get("decided_by"))
        restarted = self.service.restart()
        healthy, detail = self.service.healthy() if restarted else (False, "the restart command failed")
        if healthy:
            job.update(merge=J.MERGED, service_after_merge=detail)
            self._save(job)
            for path in (staging, Path(job["control_dir"])):
                try:
                    stg.remove_tree(path, self.build_root)
                except (stg.StagingError, OSError) as exc:
                    job["cleanup_problem"] = str(exc)
            job["staging_removed"] = not staging.exists()
            self._save(job)
            self.queue.finish(req["id"], "merged")
            self._event("build_merged", job, approval_id=req["id"], merge_commit=merged, service=detail)
            return
        # Unhealthy: put the live repo back, restart again, say so.
        stg.git(self.live, "reset", "--quiet", "--hard", before)
        back = self.service.restart()
        healthy_again, detail_again = self.service.healthy() if back else (False, "the restart command failed")
        job.update(merge=J.ROLLED_BACK, service_after_merge=detail, rolled_back_to=before,
                   service_after_rollback=detail_again, service_healthy_after_rollback=healthy_again,
                   merge_error=f"the service did not come back healthy after the merge ({detail}); the live repo "
                               f"was put back to {before[:12]}")
        self._save(job)
        self.queue.finish(req["id"], "merged-with-rollback")
        self._event("build_rolled_back", job, approval_id=req["id"], merge_commit=merged, rolled_back_to=before,
                    service=detail, service_after_rollback=detail_again)

    def _recheck_on(self, head: str, diff: stg.Diff, job: dict) -> str | None:
        """Apply the verified patch on top of the live repo's current commit in a
        throwaway index, export that tree, and run the tests on it."""
        import tempfile
        with tempfile.TemporaryDirectory(prefix="tolkienai-recheck-") as tmp:
            env = stg._index_env(self.live, self.live, tmp)
            tree = Path(tmp) / "tree"
            try:
                stg.git(self.live, "read-tree", head, env=env)
                stg.git(self.live, "apply", "--cached", "-", env=env, stdin=diff.patch)
                tree.mkdir()
                stg.git(self.live, "checkout-index", "-a", f"--prefix={tree}/", env=env)
            except stg.StagingError:
                return (f"the live repo moved on since this build started ({job['base_commit'][:7]} → {head[:7]}) "
                        "and the build no longer applies cleanly; nothing was merged")
            with open(self.logs_dir / f"{job['id']}.verify.log", "a", encoding="utf-8") as vlog:
                vlog.write(f"=== re-checking {job['id']} on top of {head} before merge ===\n")
                checks, tests = verifier.test_tree(tree, job, self.bcfg, home=self.home, log=vlog)
        job["recheck"] = {"on_commit": head, "tests": tests, "at": J.iso(self._clock())}
        bad = [c for c in checks if not c["ok"]]
        if bad:
            return (f"the live repo moved on since this build started, and on top of it the check "
                    f"'{bad[0]['name']}' fails ({bad[0]['detail']}); nothing was merged")
        return None

    # -- housekeeping -------------------------------------------------------
    def tick(self, *, execute_merges: bool = False) -> list[dict]:
        """One pass of the scheduled watcher: refresh every open job, prune what is due."""
        out = []
        for job in self.store.all():
            if job["status"] in (J.QUEUED, J.RUNNING) or (job["status"] == J.PASSED and job.get("merge") in
                                                           (None, J.AWAITING) and not job.get("merge_blocked")):
                job = self.refresh(job["id"], execute_merges=execute_merges)
            out.append(job)
        self.prune()
        return out

    def prune(self) -> list[str]:
        """Remove staging copies of denied / expired builds once their 24 hours are up."""
        pruned = []
        for job in self.store.all():
            if (job.get("merge") in (J.DENIED, J.EXPIRED) and not job.get("pruned_at")
                    and self._clock() >= float(job.get("keep_until_epoch") or 0)):
                if self._remove_staging(job, "kept 24 hours after the no; now pruned"):
                    pruned.append(job["id"])
        return pruned

    def discard(self, job_id: str) -> dict:
        """The owner's own clean-up of a finished, unmerged build's staging copy."""
        job = self.refresh(job_id)
        if job["status"] in (J.QUEUED, J.RUNNING) or job.get("merge") == J.AWAITING:
            raise BuildRefused(f"Build {job_id} is still open ({job['status']}"
                               + (f", {job['merge']}" if job.get("merge") else "") + "); nothing was removed.")
        self._remove_staging(job, "discarded by the owner")
        return self.store.load(job_id)

    def _remove_staging(self, job: dict, why: str) -> bool:
        try:
            stg.remove_tree(Path(job["staging_dir"]), self.build_root)
            stg.remove_tree(Path(job["control_dir"]), self.build_root)
        except (stg.StagingError, OSError) as exc:
            job["cleanup_problem"] = str(exc)
            self._save(job)
            return False
        job.update(pruned_at=J.iso(self._clock()), staging_removed=True)
        job.pop("resume_command", None)
        self._save(job)
        self._event("build_pruned", job, why=why)
        return True

    def full_diff(self, job_id: str) -> bytes:
        job = self.store.load(job_id)
        if not Path(job["staging_dir"]).is_dir():
            raise BuildRefused(f"The staging copy of {job_id} is gone"
                               + (f"; it was merged as {job['merge_commit'][:12]} (git show {job['merge_commit'][:12]})"
                                  if job.get("merge_commit") else "."))
        return stg.diff(self.live, Path(job["staging_dir"]), job["base_commit"]).patch
