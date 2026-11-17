"""Background commands (Hermes-parity Phase 3, item 14): /bg, /stop, /agents (= /tasks).

/bg <prompt>   run the prompt as a turn in a new conversation of its own, in the background. The
               same door rules apply (its tools, the allowlist, the approval queue); when it ends, its
               answer is reported into the conversation that asked. At most three at once.
/stop          stop every background turn of this service: each is marked stopped, any approval it
               is waiting on is abandoned (so it stops waiting at once and nothing runs), and its
               answer is dropped. A brain call already under way finishes but is not used. Running crew
               tasks are not killed mid-step (that is not safe); queued ones can be cancelled.
/agents        who is working: the crew (each bot and what it is doing), crew tasks queued / running /
               waiting for you, background turns, and approvals waiting. /tasks is the same.
"""

from __future__ import annotations

import threading
import time

from ..sessions import new_session_id
from . import Command, Reply, SlashContext, SlashError

MAX_RUNNING = 3
DOORS = {"cli": "test_chat", "web": "web", "app": "app", "telegram": "telegram", "discord": "discord"}
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


class _BackgroundDoor:
    def __init__(self, name: str):
        self.name = name

    def confirm(self, text: str) -> bool:
        return False                                   # nobody is watching: an abliterated brain stays refused

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        return None


def jobs() -> list[dict]:
    with _LOCK:
        return [{k: v for k, v in j.items() if k != "thread"} for j in _JOBS.values()]


def _run(agent, job: dict, door_name: str, brain: str | None) -> None:
    try:
        result = agent.turn(session_id=job["session_id"], text=job["prompt"], brain=brain,
                            door=_BackgroundDoor(door_name), door_name=door_name, turn_id=f"bg-{job['id']}")
        outcome, text = "done", result.text
    except Exception as exc:
        outcome, text = "failed", f"{exc.__class__.__name__}: {str(exc)[:300]}"
    with _LOCK:
        stopped = job["status"] == "stopped"
        if not stopped:
            job.update(status=outcome, finished_at=time.time(), preview=" ".join(text.split())[:200])
    if stopped:
        return
    try:                                               # report into the conversation that asked
        agent.sessions.append_note(job["origin"], door=door_name, domain="private",
                                   text=f"Background job {job['id']} ({job['prompt'][:60]}) {outcome}:\n\n{text}",
                                   note_id=f"bg-{job['id']}", kind="background", session_ref=job["session_id"])
    except Exception as exc:                           # e.g. the asking conversation is not a private one
        with _LOCK:
            job["report_error"] = str(exc)[:200]


def cmd_bg(ctx: SlashContext, args: list[str]) -> Reply:
    prompt = " ".join(args).strip()
    if not prompt:
        raise SlashError("Usage: /bg <prompt> — runs it in a separate conversation in the background.")
    with _LOCK:
        if sum(1 for j in _JOBS.values() if j["status"] == "running") >= MAX_RUNNING:
            raise SlashError(f"{MAX_RUNNING} background turns are already running. Wait, or /stop them.")
        job = {"id": f"bg{len(_JOBS) + 1}-{int(time.time()) % 100000}", "prompt": prompt,
               "session_id": new_session_id("bg"), "origin": ctx.session_id, "status": "running",
               "started_at": time.time(), "door": ctx.door}
        _JOBS[job["id"]] = job
    thread = threading.Thread(target=_run, args=(ctx.agent, job, DOORS.get(ctx.door, "test_chat"), ctx.brain),
                              daemon=True, name=f"bg-{job['id']}")
    job["thread"] = thread
    thread.start()
    return Reply(f"Started background job {job['id']} in conversation {job['session_id']}. Its answer will be "
                 "reported here; /agents shows what is running, /stop stops it.",
                 data={"job": job["id"], "session_id": job["session_id"]})


def cmd_stop(ctx: SlashContext, args: list[str]) -> Reply:
    queue = ctx.agent.tools.approvals
    with _LOCK:
        running = [j for j in _JOBS.values() if j["status"] == "running"]
        for job in running:
            job.update(status="stopped", finished_at=time.time())
    abandoned = 0
    sessions = {j["session_id"] for j in running}
    for req in queue.list():
        if req.get("session") in sessions:
            queue.abandon(req["id"], "the owner stopped the background job (/stop)")
            abandoned += 1
    ctx.agent.tools.audit.write("background_stopped", jobs=[j["id"] for j in running], approvals_abandoned=abandoned,
                                decided_by=ctx.by)
    crew_running = 0
    if ctx.crew is not None:
        crew_running = len(ctx.crew.tasks.list(statuses=("running",)))
    text = f"Stopped {len(running)} background job(s)" + (f"; abandoned {abandoned} approval(s) they were waiting on"
                                                          if abandoned else "") + "."
    if crew_running:
        text += (f" {crew_running} crew task(s) are running; they finish their current step (they are not killed "
                 "mid-step). Queued ones can be cancelled: tolkienai task cancel <id>.")
    return Reply(text, data={"stopped": [j["id"] for j in running], "approvals_abandoned": abandoned,
                             "crew_running": crew_running})


def cmd_agents(ctx: SlashContext, args: list[str]) -> Reply:
    lines, data = [], {}
    crew = ctx.crew
    if crew is None:
        from ..crew.commands import crew_for
        crew = crew_for(ctx.agent)
    roster = crew.roster()
    data["crew"] = [{k: c.get(k) for k in ("id", "name", "role", "status", "brain_effective")} for c in roster]
    lines.append("The crew:")
    for card in roster:
        doing = card.get("status") or "idle"
        lines.append(f"  {card['name']}{' (chief)' if card.get('is_chief') else ''} — {doing}")
    open_tasks = crew.tasks.list(statuses=("queued", "running", "waiting-review"))
    data["tasks"] = [{k: t.get(k) for k in ("id", "bot", "status", "title")} for t in open_tasks]
    lines.append(f"Crew tasks: {len(open_tasks)} open" + (":" if open_tasks else "."))
    lines += [f"  {t['id']} {t['status']} · {t['bot_name']} · {t['title']}" for t in open_tasks[:20]]
    bg = jobs()
    data["background"] = bg
    running = [j for j in bg if j["status"] == "running"]
    lines.append(f"Background turns: {len(running)} running" + (":" if running else "."))
    lines += [f"  {j['id']} · {int(time.time() - j['started_at'])}s · {j['prompt'][:60]}" for j in running]
    waiting = ctx.agent.tools.approvals.list()
    data["approvals_pending"] = len(waiting)
    lines.append(f"Approvals waiting for you: {len(waiting)}.")
    return Reply("\n".join(lines), data=data)


COMMANDS = [
    Command("bg", "/bg <prompt>", "Run a prompt in a separate conversation in the background; its answer is reported "
            "here.", cmd_bg, group="background", doors=("cli", "web", "app")),
    Command("stop", "/stop", "Stop every running background job (their waiting approvals are abandoned).", cmd_stop,
            group="background", capability="approvals", doors=("cli", "web", "app")),
    Command("agents", "/agents", "Show the crew, open crew tasks, background turns and waiting approvals.",
            cmd_agents, aliases=("tasks",), group="background"),
]
