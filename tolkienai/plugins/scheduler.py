"""Scheduled jobs: a cron-like scheduler in the service (Phase 2, item 3).

A job is a prompt, a cron schedule, and a kind:

  chat   reads and answers only. It runs as a turn on the `jobs` door, which
         has NO tools — so it can read nothing outside the conversation and
         change nothing. No approval is needed to create one.
  act    may use tools. It is handed to a bot (default: the chief) as a crew
         task, exactly as the owner would — so every tool call goes through the
         one tool gate: the read-only allowlist runs, everything else asks the
         owner first, as always. On top of that, creating an act job (or
         changing what it does) files an approval request in the normal queue;
         the job does not run until the owner says yes. No answer in 10
         minutes is no.

Jobs never confirm an abliterated brain's warning: such a run fails and says
why. A schedule that would fire more often than every 5 minutes is refused.
A job missed while the service was off runs once when it is back.

Routines (the bot-settings slice) stay as they are: a routine is a simple
daily/weekly/hourly task for one bot. Jobs add cron schedules, chat-only runs
and the approval gate for acting.

Stored in ~/.tolkienai/jobs.json (owner data, mode 600).
"""

from __future__ import annotations

import re
import secrets as _random
import threading
import time
import unicodedata

from .. import logs, paths
from ..approvals import ApprovalError
from ..cron import Cron, CronError
from ..storage import locked, read_json, write_json
from .base import Plugin, PluginError, route

log = logs.get("jobs")

ID = re.compile(r"^j-[0-9a-f]{8}$")
KINDS = ("chat", "act")
MAX_JOBS = 50
PROMPT_MAX = 4000
MIN_GAP_S = 300
RUNS_KEPT = 20
APPROVAL_KIND = "scheduled_job"
DOOR = "jobs"


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def _text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"A job needs its {what}.")
    body = "".join(ch for ch in value.strip() if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    if len(body) > limit:
        raise PluginError(f"The {what} is too long ({len(body):,} characters; at most {limit:,}).")
    return body


def check_schedule(expression: object, now: float) -> Cron:
    try:
        cron = Cron(expression)  # type: ignore[arg-type]
        if cron.shortest_gap(now) < MIN_GAP_S:
            raise PluginError("That schedule fires more often than every 5 minutes. Jobs cost brain time; "
                              "pick a slower schedule.")
        return cron
    except CronError as exc:
        raise PluginError(str(exc)) from None


class JobDoor:
    """The door a chat job's turn comes through. Nobody is there to confirm anything."""
    name = DOOR

    def confirm(self, text: str) -> bool:
        return False

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        return None


class JobStore:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock

    def _load(self) -> dict:
        data = read_json(self.path, None)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            data = {"version": 1, "note": "TolkienAI scheduled jobs.", "jobs": []}
        return data

    def _save(self, data: dict) -> None:
        paths.ensure_private_dir(self.path.parent)
        write_json(self.path, data)

    @staticmethod
    def view(job: dict) -> dict:
        out = {k: job.get(k) for k in ("id", "title", "kind", "prompt", "schedule", "bot", "brain", "session_id",
                                       "enabled", "state", "approval_id", "created_at", "updated_at", "runs",
                                       "running", "last_error", "last_result")}
        out["next_run_at"] = _iso(job.get("next_run_epoch")) if job.get("enabled") and job["state"] == "active" \
            else None
        out["last_run_at"] = _iso(job.get("last_run_epoch"))
        out["history"] = list(job.get("history") or [])[-RUNS_KEPT:]
        out["needs_approval"] = job["kind"] == "act"
        return out

    def all(self) -> list[dict]:
        with locked(self.path):
            return self._load()["jobs"]

    def get(self, job_id: str) -> dict:
        found = next((j for j in self.all() if j["id"] == job_id), None)
        if found is None:
            raise PluginError(f"There is no job {job_id}.", "not_found")
        return found

    def mutate(self, job_id: str | None, change) -> dict:
        """Apply `change(data, job)` under the lock and save. job_id None = change(data, None) adds one."""
        with locked(self.path):
            data = self._load()
            job = None
            if job_id is not None:
                job = next((j for j in data["jobs"] if j["id"] == job_id), None)
                if job is None:
                    raise PluginError(f"There is no job {job_id}.", "not_found")
            result = change(data, job)
            self._save(data)
            return result


class Scheduler(Plugin):
    id = "scheduled-jobs"
    name = "Scheduled jobs"
    category = "automation"
    summary = "Cron-like jobs: chat-only jobs run on their own; jobs that act need your yes first."
    description = (__doc__ or "").strip()
    has_loop = True
    poll_s = 20.0

    def __init__(self, host):
        super().__init__(host)
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self.run_inline = False                 # tests: run a due job in the calling thread

    @property
    def store(self) -> JobStore:
        return JobStore(self.host.home / "jobs.json", clock=getattr(self, "clock", time.time))

    def now(self) -> float:
        return getattr(self, "clock", time.time)()

    # -- the owner's side -----------------------------------------------------------
    def _approval(self, job: dict) -> str:
        queue = self.host.agent.tools.approvals
        who = job["bot"] or "the chief"
        req = queue.request(kind=APPROVAL_KIND, detached=True, door="jobs",
                            action=f"scheduled job {job['id']} ({job['title']}): on \"{job['schedule']}\", hand "
                                   f"{who} this task, with its tools: {job['prompt'][:600]}",
                            why="a scheduled job that may act (use tools) runs only after your yes",
                            effects="each run is a crew task; tool calls still go through the allowlist and "
                                    "ask you first when they are not on it",
                            meta={"scheduled_job": job["id"], "bot": job["bot"]})
        return req["id"]

    def create(self, body: dict, *, by: str) -> dict:
        kind = body.get("kind", "chat")
        if kind not in KINDS:
            raise PluginError("`kind` is chat (reads and answers only) or act (may use tools; needs your yes).")
        prompt = _text(body.get("prompt"), "prompt", PROMPT_MAX)
        now = self.now()
        cron = check_schedule(body.get("schedule"), now)
        title = " ".join(str(body.get("title") or "").split())[:80] or " ".join(prompt.split())[:60]
        bot = body.get("bot") or None
        crew = self.host.crew
        if bot is not None:
            bot = crew.bots.get(str(bot))["id"]
        if kind == "act":                     # the bot's Access settings decide who may give it work, jobs too
            crew.check_access(crew.bots.get(bot or "chief"), "job", by)
        brain = body.get("brain") or None
        if brain is not None:
            if kind == "act":
                raise PluginError("An act job runs on its bot's brain; leave `brain` out (set the bot's brain).")
            if brain not in self.host.agent.brains:
                raise PluginError(f"There is no {brain!r} brain here.")
            if self.host.agent.brains[brain].kind == "abliterated":
                raise PluginError("A job can never run on an abliterated brain: nobody is there to confirm it.")
        session = body.get("session_id") or None
        if session is not None and (not isinstance(session, str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$",
                                                                                 session)):
            raise PluginError("`session_id` uses letters, digits, dot, dash and underscore only.")
        job_id = "j-" + _random.token_hex(4)
        job = {"id": job_id, "title": title, "kind": kind, "prompt": prompt, "schedule": cron.expression,
               "bot": bot, "brain": brain, "session_id": session or f"job-{job_id}",
               "enabled": body.get("enabled", True) is not False,
               "state": "awaiting_approval" if kind == "act" else "active", "approval_id": None,
               "created_at": _iso(now), "updated_at": _iso(now), "created_by": by,
               "next_run_epoch": cron.next_after(now), "last_run_epoch": None, "runs": 0, "running": False,
               "last_error": None, "last_result": None, "history": []}

        def add(data, _):
            if len(data["jobs"]) >= MAX_JOBS:
                raise PluginError(f"There are already {MAX_JOBS} jobs. Delete one first.", "conflict")
            data["jobs"].append(job)
            return job

        self.store.mutate(None, add)
        if kind == "act":
            approval = self._approval(job)
            job = self.store.mutate(job_id, lambda d, j: j.update(approval_id=approval) or j)
        self.host.audit.write("job_created", job=job_id, kind=kind, schedule=job["schedule"], bot=bot,
                              decided_by=by, approval_id=job["approval_id"])
        return self.store.view(job)

    def update(self, job_id: str, body: dict, *, by: str) -> dict:
        unknown = set(body) - {"title", "prompt", "schedule", "enabled"}
        if unknown:
            raise PluginError(f"These cannot be changed: {', '.join(sorted(unknown))}. Make a new job instead.")
        now = self.now()
        changes: dict = {}
        if "title" in body:
            changes["title"] = " ".join(str(body["title"] or "").split())[:80]
        if "prompt" in body:
            changes["prompt"] = _text(body["prompt"], "prompt", PROMPT_MAX)
        if "schedule" in body:
            cron = check_schedule(body["schedule"], now)
            changes.update(schedule=cron.expression, next_run_epoch=cron.next_after(now))
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise PluginError("`enabled` is true or false.")
            changes["enabled"] = body["enabled"]
        before = self.store.get(job_id)
        reapprove = before["kind"] == "act" and (("prompt" in changes and changes["prompt"] != before["prompt"])
                                                 or ("schedule" in changes
                                                     and changes["schedule"] != before["schedule"]))
        if "enabled" in changes and changes["enabled"] and not before["enabled"]:
            changes["next_run_epoch"] = Cron(changes.get("schedule", before["schedule"])).next_after(now)

        def apply(data, job):
            job.update(changes, updated_at=_iso(now))
            if reapprove:
                job.update(state="awaiting_approval", approval_id=None)
            return job

        job = self.store.mutate(job_id, apply)
        if reapprove:                       # what it does changed: the old yes does not cover it
            approval = self._approval(job)
            job = self.store.mutate(job_id, lambda d, j: j.update(approval_id=approval) or j)
        self.host.audit.write("job_changed", job=job_id, changed=sorted(changes), decided_by=by,
                              approval_id=job["approval_id"] if reapprove else None)
        return self.store.view(job)

    def ask_again(self, job_id: str, *, by: str) -> dict:
        job = self.store.get(job_id)
        if job["kind"] != "act" or job["state"] != "refused":
            raise PluginError("Only an act job whose approval was refused or lapsed can ask again.", "conflict")
        approval = self._approval(job)
        job = self.store.mutate(job_id, lambda d, j: j.update(state="awaiting_approval", approval_id=approval) or j)
        self.host.audit.write("job_approval_asked_again", job=job_id, approval_id=approval, decided_by=by)
        return self.store.view(job)

    def delete(self, job_id: str, *, by: str) -> dict:
        def drop(data, job):
            data["jobs"].remove(job)
            return job
        job = self.store.mutate(job_id, drop)
        if job.get("approval_id") and job["state"] == "awaiting_approval":
            try:
                self.host.agent.tools.approvals.abandon(job["approval_id"], "the scheduled job was deleted")
            except ApprovalError:
                pass
        self.host.audit.write("job_deleted", job=job_id, decided_by=by)
        return self.store.view(job)

    # -- the loop -----------------------------------------------------------------------
    def sync_approvals(self) -> None:
        """Turn the owner's yes / no on an act job into its state. A yes is consumed exactly once."""
        queue = self.host.agent.tools.approvals
        for job in self.store.all():
            if job["state"] != "awaiting_approval" or not job.get("approval_id"):
                continue
            try:
                queue.list()                         # lapses what has lapsed (no answer in time = no)
                status = queue.get(job["approval_id"])["status"]
            except ApprovalError:
                status = "abandoned"
            asked = job["approval_id"]

            def settle(new_state: str):
                """Only if the job still waits on THIS request: a prompt or schedule changed meanwhile has
                asked again, and the old answer must not decide the new action."""
                def change(d, j):
                    if j["state"] != "awaiting_approval" or j.get("approval_id") != asked:
                        return False
                    j["state"] = new_state
                    if new_state == "active":
                        j["next_run_epoch"] = Cron(j["schedule"]).next_after(self.now())
                    return True
                try:
                    return self.store.mutate(job["id"], change)
                except PluginError:                  # deleted meanwhile
                    return False

            if status == "approved":
                try:
                    queue.consume(asked)
                    queue.finish(asked, "the scheduled job is now active")
                except ApprovalError:
                    continue
                if settle("active"):
                    self.host.audit.write("job_approved", job=job["id"], approval_id=asked)
            elif status in ("denied", "expired", "abandoned"):
                if settle("refused"):
                    self.host.audit.write("job_refused", job=job["id"], approval_id=asked, status=status)

    def tick(self) -> list[str]:
        """One pass: settle approvals, then start each due job. Returns the ids started."""
        self.sync_approvals()
        now = self.now()

        def claim(data, _):
            due = []
            for job in data["jobs"]:
                if (job["enabled"] and job["state"] == "active" and not job.get("running")
                        and (job.get("next_run_epoch") or 0) <= now):
                    job.update(running=True, last_run_epoch=now, runs=int(job.get("runs") or 0) + 1,
                               next_run_epoch=Cron(job["schedule"]).next_after(now))
                    due.append(dict(job))
            return due

        started = []
        for job in self.store.mutate(None, claim):
            started.append(job["id"])
            if self.run_inline:
                self.run(job)
            else:
                threading.Thread(target=self.run, args=(job,), daemon=True, name=f"job-{job['id']}").start()
        return started

    def run(self, job: dict) -> dict:
        record: dict = {"at": _iso(self.now()), "status": "failed"}
        try:
            if job["kind"] == "chat":
                result = self.host.agent.turn(session_id=job["session_id"], text=job["prompt"], brain=job["brain"],
                                              door=JobDoor(), door_name=DOOR, turn_id=f"job-{job['id']}-{job['runs']}")
                record.update(status="done", turn_id=result.turn_id, brain=result.brain,
                              preview=" ".join(result.text.split())[:200])
            else:
                crew = self.host.crew
                bot = crew.bots.get(job["bot"] or "chief")
                crew.check_access(bot, "job", job.get("created_by") or "")    # as the device that made the job
                task, _ = crew.assign(job["prompt"], bot=bot, by=f"job:{job['id']}", door="job",
                                      origin_session=job["session_id"], how="job",
                                      why=f"scheduled job {job['id']} ({job['title']})")
                record.update(status="handed", task_id=task["id"],
                              preview=f"handed to {bot['name']} as task {task['id']}")
        except Exception as exc:                    # a failing job is a result, never a crash of the loop
            record["error"] = (str(exc) or exc.__class__.__name__)[:400]
            log.warning("job_failed", extra={"job": job["id"], "error": record["error"]})

        def done(data, j):
            j["running"] = False
            j["last_error"] = record.get("error")
            j["last_result"] = record.get("preview")
            j["history"] = (list(j.get("history") or []) + [record])[-RUNS_KEPT:]
            return j

        try:
            self.store.mutate(job["id"], done)
        except PluginError:                         # deleted while it ran
            pass
        self.host.audit.write("job_ran", job=job["id"], kind=job["kind"], status=record["status"], bot=job.get("bot"),
                              task_id=record.get("task_id"), turn_id=record.get("turn_id"), error=record.get("error"))
        return record

    def loop(self, stop, is_on) -> None:
        # Running state does not survive a restart: a job marked running when the service stopped is freed.
        try:
            self.store.mutate(None, lambda d, _: [j.update(running=False) for j in d["jobs"]])
        except Exception:
            pass
        while not stop.wait(self.poll_s):
            if not is_on():
                continue
            try:
                self.tick()
            except Exception as exc:
                log.error("jobs_tick_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})

    def routes(self):
        return [route("GET", r"/api/v1/jobs", "chat", _list, "every job"),
                route("POST", r"/api/v1/jobs", "approvals", _create, "make a job"),
                route("GET", r"/api/v1/jobs/(j-[0-9a-f]{8})", "chat", _get, "one job"),
                route("PUT", r"/api/v1/jobs/(j-[0-9a-f]{8})", "approvals", _put, "change a job"),
                route("DELETE", r"/api/v1/jobs/(j-[0-9a-f]{8})", "approvals", _delete, "delete a job"),
                route("POST", r"/api/v1/jobs/(j-[0-9a-f]{8})/(enable|disable)", "approvals", _switch,
                      "switch a job on or off"),
                route("POST", r"/api/v1/jobs/(j-[0-9a-f]{8})/ask-again", "approvals", _ask_again,
                      "ask for approval again"),
                route("POST", r"/api/v1/jobs/(j-[0-9a-f]{8})/run", "approvals", _run_now, "run a job now")]


def _p(app) -> Scheduler:
    return app.plugins.get(Scheduler.id)


def _by(node) -> str:
    return f"node:{node['id']}"


def _list(app, req, node, match):
    plugin = _p(app)
    plugin.sync_approvals()
    return {"jobs": [plugin.store.view(j) for j in plugin.store.all()], "kinds": list(KINDS),
            "engine": {"running": True, "poll_s": plugin.poll_s, "min_gap_s": MIN_GAP_S}}


def _create(app, req, node, match):
    return {"job": _p(app).create(app._body(req), by=_by(node))}


def _get(app, req, node, match):
    plugin = _p(app)
    plugin.sync_approvals()
    return {"job": plugin.store.view(plugin.store.get(match.group(1)))}


def _put(app, req, node, match):
    return {"job": _p(app).update(match.group(1), app._body(req), by=_by(node))}


def _delete(app, req, node, match):
    return {"deleted": _p(app).delete(match.group(1), by=_by(node))["id"]}


def _switch(app, req, node, match):
    return {"job": _p(app).update(match.group(1), {"enabled": match.group(2) == "enable"}, by=_by(node))}


def _ask_again(app, req, node, match):
    return {"job": _p(app).ask_again(match.group(1), by=_by(node))}


def _run_now(app, req, node, match):
    plugin = _p(app)
    plugin.sync_approvals()
    job = plugin.store.get(match.group(1))
    def claim(d, j):                          # checked and claimed under the store's lock: never twice at once
        if j["state"] != "active":
            raise PluginError("This job is waiting for your approval (or was refused); it cannot run yet.",
                              "conflict")
        if j.get("running"):
            raise PluginError("This job is running now.", "conflict")
        j.update(running=True, runs=int(j.get("runs") or 0) + 1, last_run_epoch=plugin.now())
        return j

    plugin.store.mutate(job["id"], claim)
    plugin.host.audit.write("job_run_now", job=job["id"], decided_by=_by(node))
    return {"run": plugin.run(plugin.store.get(job["id"]))}
